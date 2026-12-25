"""IPv6 bind family, bracketed authority and a live ``::1`` start (issue #134).

The probe that chooses the port built an ``AF_INET`` socket and bound a
2-tuple, so ``serve(host="::")`` and ``serve(host="::1")`` died with
``socket.gaierror [Errno -9]`` before ``build_app`` or uvicorn were reached.
The family is data the platform answers (``getaddrinfo``), not a constant in
this module, and the address it returns is what must be bound.

The other half of the issue is the *spelling* of an IPv6 authority: a URL
authority and a ``Host`` header both write an IPv6 literal in brackets
(``http://[::1]:8090``, ``Host: [2001:db8::1]:8090``). ``_host_authority`` is
the one place that decision lives, and the tests here assert the *emitted*
strings — the metadata document and the startup lines — rather than the
helper's own return value, so dropping the helper at one of its call sites
is red even while the helper's unit test stays green.

The live test is a real child process on ``::1`` with a real TCP connect and
real HTTP requests. It skips only when ``AF_INET6`` itself cannot bind on
this host; a child that does not come up on a host that *has* ``::1`` is a
failure, not a skip (the sibling subprocess test skips there, which is why a
regression in the probe would have gone yellow instead of red).

Sanitisation: ``2001:db8::1`` is the RFC 3849 documentation prefix and
``guaipeca.example.test`` the reserved test TLD, both deliberately unroutable
and assigned to nobody.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import ClassVar, Self

import pytest
from starlette.testclient import TestClient

# Ensure project root is on sys.path (same preamble as the other HTTP tests)
PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import guaipeca.mcp_sdk.http as http_module
from guaipeca.config import ServerConfig
from guaipeca.mcp_sdk.http import _pick_port, _probe_bind, serve

# ---- Host capability, measured rather than assumed --------------------------


def _ipv6_loopback_available() -> bool:
    """Whether an ``AF_INET6`` socket can bind ``::1`` on this host."""
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as sock:
            sock.bind(("::1", 0))
    except OSError:
        return False
    return True


def _wildcard_ipv6_available() -> bool:
    """Whether an ``AF_INET6`` socket can bind ``::`` on this host."""
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as sock:
            sock.bind(("::", 0))
    except OSError:
        return False
    return True


requires_ipv6_loopback = pytest.mark.skipif(
    not _ipv6_loopback_available(), reason="this host cannot bind an AF_INET6 socket on ::1"
)
requires_wildcard_ipv6 = pytest.mark.skipif(
    not _wildcard_ipv6_available(), reason="this host cannot bind an AF_INET6 socket on ::"
)


# ---- Socket doubles: the family and the sockaddr are observed, not assumed ---


class _FakeSocket:
    """Stands in for ``socket.socket``; records how it was built and bound."""

    instances: ClassVar[list[_FakeSocket]] = []

    def __init__(self, family=socket.AF_INET, type=socket.SOCK_STREAM, proto=0, *args, **kwargs):
        self.family = family
        self.type = type
        self.proto = proto
        self.options: list[tuple] = []
        self.bound = None
        _FakeSocket.instances.append(self)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info) -> bool:
        return False

    def setsockopt(self, *args, **kwargs) -> None:
        self.options.append(args)

    def bind(self, sockaddr) -> None:
        self.bound = sockaddr


def _getaddrinfo_returning(record):
    """A ``getaddrinfo`` stub that answers with ``record`` and logs the call."""
    calls: list[tuple] = []

    def _getaddrinfo(host, port, *args, **kwargs):
        calls.append((host, port, args, kwargs))
        return [record]

    return _getaddrinfo, calls


class _RefusingSocket(_FakeSocket):
    """A ``_FakeSocket`` whose ``bind`` refuses the sockaddrs it is told to.

    The platform's answer to an address this host does not own is a bind
    error, so a stubbed resolver alone cannot express "the first record is
    not bindable here". Injecting the refusal keeps the test independent of
    this host's IPv6 support and of its resolver.
    """

    failures: ClassVar[dict[tuple, OSError]] = {}

    def bind(self, sockaddr) -> None:
        failure = _RefusingSocket.failures.get(sockaddr)
        if failure is not None:
            raise failure
        super().bind(sockaddr)


def _record(family, sockaddr):
    """One ``getaddrinfo`` record, in the shape the probe unpacks."""
    return (family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", sockaddr)


def _getaddrinfo_returning_all(records):
    """A ``getaddrinfo`` stub that answers with every record, in order."""

    def _getaddrinfo(host, port, *args, **kwargs):
        return list(records)

    return _getaddrinfo


@pytest.fixture(autouse=True)
def _fresh_fake_sockets():
    _FakeSocket.instances.clear()
    _RefusingSocket.failures.clear()
    yield
    _FakeSocket.instances.clear()
    _RefusingSocket.failures.clear()


# ---- T1: the probe takes its family from getaddrinfo ------------------------


@pytest.mark.parametrize(
    ("host", "family", "sockaddr"),
    [
        ("::1", socket.AF_INET6, ("::1", 8090, 0, 0)),
        ("127.0.0.1", socket.AF_INET, ("127.0.0.1", 8090)),
    ],
    ids=["ipv6-literal", "ipv4-literal"],
)
def test_probe_bind_uses_the_family_getaddrinfo_returns(monkeypatch, host, family, sockaddr):
    """The socket is built with the record's family, not a hard-coded AF_INET.

    Red on the unfixed module on every host, IPv6 or not: the constant wins
    over the record, so the IPv6 case builds an ``AF_INET`` socket.
    """
    getaddrinfo, calls = _getaddrinfo_returning(
        (family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", sockaddr)
    )
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket, "socket", _FakeSocket)

    _probe_bind(host, 8090)

    assert calls, "the probe did not consult getaddrinfo"
    assert calls[0][0] == host
    sock = _FakeSocket.instances[-1]
    assert sock.family == family
    assert sock.type == socket.SOCK_STREAM


def test_probe_bind_binds_the_sockaddr_verbatim(monkeypatch):
    """The 4-tuple the record carried reaches ``bind`` unchanged.

    The scope id (fourth element) survives: rebuilding the address from
    ``(host, port)`` would drop it.
    """
    sockaddr = ("fe80::1", 8090, 0, 5)
    getaddrinfo, _ = _getaddrinfo_returning(
        (socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", sockaddr)
    )
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket, "socket", _FakeSocket)

    _probe_bind("guaipeca.example.test", 8090)

    assert _FakeSocket.instances[-1].bound == sockaddr


def test_probe_bind_follows_getaddrinfo_for_a_hostname(monkeypatch):
    """A host name is resolved here, so ``server.host`` may be one.

    The record says IPv6 for a name with no colon in it: an ``":" in host``
    sniff yields ``AF_INET`` and is red.
    """
    sockaddr = ("2001:db8::7", 8090, 0, 0)
    getaddrinfo, _ = _getaddrinfo_returning(
        (socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", sockaddr)
    )
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket, "socket", _FakeSocket)

    _probe_bind("guaipeca.example.test", 8090)

    assert _FakeSocket.instances[-1].family == socket.AF_INET6


def test_pick_port_does_not_retry_a_family_error(monkeypatch, caplog):
    """A family failure propagates unchanged: no IPv4 fallback, no retry.

    ``gaierror`` is an ``OSError``, so it reaches the errno filter; a
    fallback that swallowed it into the next port would be red here.
    """
    failure = socket.gaierror(-9, "Address family for hostname not supported")

    def _probe(host, port):
        raise failure

    monkeypatch.setattr(http_module, "_probe_bind", _probe)

    with caplog.at_level(logging.WARNING), pytest.raises(socket.gaierror) as excinfo:
        _pick_port("::1", 18090)

    assert excinfo.value is failure
    assert caplog.records == [], f"the failed probe was retried or reported: {caplog.text}"


@requires_ipv6_loopback
def test_pick_port_returns_a_free_ipv6_loopback_port():
    """A real ``AF_INET6`` probe on ``::1``: the defect this issue is about."""
    port = _pick_port("::1", 18090)

    assert isinstance(port, int)
    with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as sock:
        sock.bind(("::1", port))


# ---- F1/F2: the probe walks the records and asks uvicorn's question --------


@pytest.mark.parametrize(
    "error_number",
    [errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT],
    ids=["eaddrnotavail", "eafnosupport"],
)
def test_probe_bind_falls_through_a_record_this_host_cannot_bind(monkeypatch, error_number):
    """A name whose first record is unavailable binds through the next record.

    The record order is the one glibc answers without ``AI_ADDRCONFIG`` on a
    host whose IPv6 is disabled — the v6 record first, the v4 record second.
    Base bound ``127.0.0.1`` for that name and served; a probe that takes
    record ``[0]`` alone aborts the start, which is F1. ``asyncio`` skips
    both of these errnos for the next record (bpo-30945), and so must this.
    """
    unavailable = ("2001:db8::1", 8090, 0, 0)
    bindable = ("127.0.0.1", 8090)
    getaddrinfo = _getaddrinfo_returning_all(
        [_record(socket.AF_INET6, unavailable), _record(socket.AF_INET, bindable)]
    )
    _RefusingSocket.failures[unavailable] = OSError(error_number, "record not bindable")
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket, "socket", _RefusingSocket)

    _probe_bind("localhost", 8090)

    assert [sock.bound for sock in _RefusingSocket.instances] == [None, bindable]


def test_probe_bind_raises_the_last_error_when_no_record_binds(monkeypatch):
    """Exhausting the records re-raises the last platform error, not a new one."""
    first = ("2001:db8::1", 8090, 0, 0)
    second = ("2001:db8::2", 8090, 0, 0)
    getaddrinfo = _getaddrinfo_returning_all(
        [_record(socket.AF_INET6, first), _record(socket.AF_INET6, second)]
    )
    failures = {
        first: OSError(errno.EADDRNOTAVAIL, "first record"),
        second: OSError(errno.EAFNOSUPPORT, "second record"),
    }
    _RefusingSocket.failures.update(failures)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket, "socket", _RefusingSocket)

    with pytest.raises(OSError) as excinfo:
        _probe_bind("guaipeca.example.test", 8090)

    assert excinfo.value is failures[second]


def test_probe_bind_does_not_fall_through_a_busy_record(monkeypatch):
    """``EADDRINUSE`` keeps its meaning: the port is taken, no record is spared.

    A guard, green before and after the walk — the walk must not turn a busy
    port into a free one by binding another record instead, because
    ``_pick_port`` advances the port on exactly this errno.
    """
    busy = ("127.0.0.1", 8090)
    getaddrinfo = _getaddrinfo_returning_all(
        [_record(socket.AF_INET, busy), _record(socket.AF_INET6, ("::1", 8090, 0, 0))]
    )
    failure = OSError(errno.EADDRINUSE, "Address already in use")
    _RefusingSocket.failures[busy] = failure
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket, "socket", _RefusingSocket)

    with pytest.raises(OSError) as excinfo:
        _probe_bind("localhost", 8090)

    assert excinfo.value is failure
    assert len(_RefusingSocket.instances) == 1


def test_probe_bind_sets_ipv6_v6only_on_an_ipv6_record(monkeypatch):
    """An ``AF_INET6`` probe socket is v6-only before it binds, as uvicorn's is.

    ``asyncio.create_server`` sets ``IPV6_V6ONLY`` on every ``AF_INET6``
    socket it binds. A dual-stack probe instead reports ``EADDRINUSE`` for a
    port an IPv4-only listener holds, and ``_pick_port`` moves a ``::`` bind
    one port above the one uvicorn then binds. The option and its value are
    asserted; "the bind succeeded" cannot see this.
    """
    getaddrinfo = _getaddrinfo_returning_all([_record(socket.AF_INET6, ("::", 8090, 0, 0))])
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket, "socket", _FakeSocket)

    _probe_bind("::", 8090)

    sock = _FakeSocket.instances[-1]
    assert (socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1) in sock.options


def test_probe_bind_does_not_set_ipv6_v6only_on_an_ipv4_record(monkeypatch):
    """The option is IPv6-only; a v4 socket sets none, so no platform refuses it."""
    getaddrinfo = _getaddrinfo_returning_all([_record(socket.AF_INET, ("127.0.0.1", 8090))])
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket, "socket", _FakeSocket)

    _probe_bind("127.0.0.1", 8090)

    sock = _FakeSocket.instances[-1]
    assert not any(option[0] == socket.IPPROTO_IPV6 for option in sock.options)


# ---- I1: the probe asks the question uvicorn's bind asks -------------------


def test_probe_bind_raises_when_a_later_record_is_busy(monkeypatch):
    """One busy record condemns the port although an earlier record binds.

    ``asyncio.create_server`` binds *every* record of a name, so a name whose
    ``::1`` record is free and whose ``127.0.0.1`` record is taken still fails
    the server that is about to start. A probe that returns at the first
    bindable record passes here and uvicorn then exits 3 on the busy record —
    I1. Red before the probe stopped at the first bind.
    """
    bindable = ("::1", 8090, 0, 0)
    busy = ("127.0.0.1", 8090)
    getaddrinfo = _getaddrinfo_returning_all(
        [_record(socket.AF_INET6, bindable), _record(socket.AF_INET, busy)]
    )
    failure = OSError(errno.EADDRINUSE, "Address already in use")
    _RefusingSocket.failures[busy] = failure
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket, "socket", _RefusingSocket)

    with pytest.raises(OSError) as excinfo:
        _probe_bind("localhost", 8090)

    assert excinfo.value is failure
    assert [sock.bound for sock in _RefusingSocket.instances] == [bindable, None]


def test_probe_bind_probes_every_record_when_all_bind(monkeypatch):
    """Every record is asked, not just the first one that binds.

    ``create_server`` binds each record in turn; a probe that returns on the
    first success has checked half the question. Red before the walk was
    added: one socket was built for two bindable records.
    """
    first = ("::1", 8090, 0, 0)
    second = ("127.0.0.1", 8090)
    getaddrinfo = _getaddrinfo_returning_all(
        [_record(socket.AF_INET6, first), _record(socket.AF_INET, second)]
    )
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket, "socket", _FakeSocket)

    _probe_bind("localhost", 8090)

    assert [sock.bound for sock in _FakeSocket.instances] == [first, second]


def test_probe_bind_does_not_raise_for_a_skipped_record_after_a_bind(monkeypatch):
    """A record this host cannot bind does not fail a name that did bind.

    The F1 case in the other order: the bindable record comes first and the
    unavailable one second. Red before, because the second record was never
    probed; after the walk it pins the other half of the contract, that the
    last skipped error is raised only when nothing bound at all — re-raising
    ``last_error`` unconditionally is red here.
    """
    bindable = ("127.0.0.1", 8090)
    unavailable = ("2001:db8::1", 8090, 0, 0)
    getaddrinfo = _getaddrinfo_returning_all(
        [_record(socket.AF_INET, bindable), _record(socket.AF_INET6, unavailable)]
    )
    _RefusingSocket.failures[unavailable] = OSError(errno.EADDRNOTAVAIL, "record not bindable")
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket, "socket", _RefusingSocket)

    _probe_bind("localhost", 8090)

    assert [sock.bound for sock in _RefusingSocket.instances] == [bindable, None]


def test_pick_port_advances_past_a_busy_record_and_not_past_a_free_one(monkeypatch, caplog):
    """The busy name moves exactly one port, to the port uvicorn then binds.

    Both records are free at 18091 and only ``127.0.0.1`` is held at 18090, so
    the answer is 18090 + 1: a probe that skips past a genuinely free port
    would answer 18092 and be red here, and the pre-fix probe answered 18090.
    """
    ports_seen: list[int] = []

    def _getaddrinfo(host, port, *args, **kwargs):
        ports_seen.append(port)
        return [
            _record(socket.AF_INET6, ("::1", port, 0, 0)),
            _record(socket.AF_INET, ("127.0.0.1", port)),
        ]

    _RefusingSocket.failures[("127.0.0.1", 18090)] = OSError(
        errno.EADDRINUSE, "Address already in use"
    )
    monkeypatch.setattr(socket, "getaddrinfo", _getaddrinfo)
    monkeypatch.setattr(socket, "socket", _RefusingSocket)

    with caplog.at_level(logging.WARNING):
        picked = _pick_port("localhost", 18090)

    assert picked == 18091
    assert ports_seen == [18090, 18091], f"the probe skipped past a free port: {ports_seen}"
    assert caplog.messages == ["Port 18090 in use, trying 18091"]


# ---- Harness: the app is real, uvicorn's run loop is a recorder ------------


class _Stub:
    """``GuaipecaMCPServer`` stand-in: no model, no searcher (the sibling tests')."""

    def __init__(self, config):
        self.config = config

    def _tools_with_corpus_enum(self) -> list[dict]:
        return []


def _stub_config(auth_token=None, host="127.0.0.1", port=8090) -> object:
    """A config object with the ``server`` section ``build_app`` reads."""
    config = type("Config", (), {})()
    config.server = ServerConfig()
    config.server.host = host
    config.server.port = port
    config.server.auth_token = auth_token
    config.corpora = []
    config.get_corpus = lambda name: None
    return config


def _record_uvicorn(monkeypatch) -> dict:
    """Replace uvicorn's server with a recorder; no listener is opened."""
    import uvicorn

    captured: dict = {}

    def _config(app, host=None, port=None, **kwargs):
        captured["app"] = app
        captured["host"] = host
        captured["port"] = port
        captured["config_kwargs"] = kwargs
        return {"app": app, "host": host, "port": port}

    class _RecordingServer:
        def __init__(self, config):
            captured["server_config"] = config

        def run(self) -> None:
            captured["ran"] = True

    monkeypatch.setattr(uvicorn, "Config", _config)
    monkeypatch.setattr(uvicorn, "Server", _RecordingServer)
    return captured


def _free_ipv6_port() -> int:
    """A port the kernel has just shown to be free on ``::``."""
    with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as sock:
        sock.bind(("::", 0))
        return sock.getsockname()[1]


def _metadata_of(app, base_url: str) -> dict:
    with TestClient(app, base_url=base_url) as client:
        response = client.get("/.well-known/oauth-protected-resource")
    assert response.status_code == 200, response.text
    return response.json()


# ---- T3: serve tells the app the bound port and prints a valid authority ----


def test_serve_passes_the_actual_port_to_build_app(monkeypatch):
    """The advertised port is the one uvicorn bound, not ``server.port``.

    ``server.port`` stays 8090 and the probe returns 43210: a ``serve`` that
    passes nothing, or passes ``server.port``, advertises 8090.
    """
    config = _stub_config(auth_token="tok", port=8090)
    captured = _record_uvicorn(monkeypatch)
    monkeypatch.setattr(http_module, "_pick_port", lambda host, port: 43210)

    serve(config, _Stub(config), "127.0.0.1", 8090)

    assert captured["host"] == "127.0.0.1"
    assert captured["port"] == 43210
    assert captured["ran"] is True
    body = _metadata_of(captured["app"], "http://127.0.0.1:43210")
    assert body["resource"] == "http://127.0.0.1:43210"
    assert body["authorization_servers"] == ["http://127.0.0.1:43210"]


def test_serve_reports_a_bracketed_ipv6_url(monkeypatch, capsys, caplog):
    """Both startup lines name ``http://[::1]:8090``, not ``http://::1:8090``."""
    config = _stub_config(auth_token="tok", host="::1")
    _record_uvicorn(monkeypatch)
    monkeypatch.setattr(http_module, "_pick_port", lambda host, port: 8090)

    with caplog.at_level(logging.INFO):
        serve(config, _Stub(config), "::1", 8090)

    stderr = capsys.readouterr().err
    assert "Guaipeca MCP server listening on http://[::1]:8090" in stderr
    assert "http://::1:8090" not in stderr
    assert "Starting Guaipeca MCP server (HTTP/Streamable) on [::1]:8090" in caplog.text


@requires_wildcard_ipv6
def test_serve_host_ipv6_reaches_uvicorn(monkeypatch, capsys):
    """AC1a: a ``::`` bind passes the probe, builds the app and reaches uvicorn.

    The token is a precondition, not a workaround: an unauthenticated
    non-loopback bind is refused by design.
    """
    port = _free_ipv6_port()
    config = _stub_config(auth_token="tok", host="::", port=port)
    captured = _record_uvicorn(monkeypatch)

    serve(config, _Stub(config), "::", port)

    assert captured["host"] == "::"
    assert captured["port"] == port
    assert captured["ran"] is True
    assert f"http://[::]:{port}" in capsys.readouterr().err


def test_serve_concrete_ipv6_bind_fails_with_a_named_oserror():
    """AC1b: an address this host does not own fails as OSError, not gaierror.

    ``None`` for both arguments proves the failure lands before the config or
    the server instance is touched — so before model load and before build_app.
    """
    with pytest.raises(OSError) as excinfo:
        serve(None, None, "2001:db8::1", 18090)

    failure = excinfo.value
    assert not isinstance(failure, socket.gaierror), f"the family bug is back: {failure!r}"
    assert failure.errno in (errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT), failure


@requires_wildcard_ipv6
def test_serve_refuses_an_unauthenticated_wildcard_bind(monkeypatch, capsys):
    """The exposure refusal still precedes every URL decision."""
    port = _free_ipv6_port()
    config = _stub_config(auth_token=None, host="::", port=port)
    _record_uvicorn(monkeypatch)

    with pytest.raises(SystemExit) as excinfo:
        serve(config, _Stub(config), "::", port)

    assert excinfo.value.code == 1
    assert "Error: refusing to serve an unauthenticated public bind" in capsys.readouterr().err


def test_serve_refuses_zone_scoped_host_before_probe(monkeypatch, capsys):
    """serve() refuses a zone host before _pick_port, so unowned hosts cannot
    raise an OSError traceback first (#227)."""
    config = _stub_config(auth_token="tok", host="127.0.0.1")

    def _probe_must_not_run(*args, **kwargs):
        raise AssertionError("_pick_port ran before the zone-scoped host refusal")

    monkeypatch.setattr(http_module, "_pick_port", _probe_must_not_run)
    with pytest.raises(SystemExit) as excinfo:
        serve(config, _Stub(config), "fe80::1%lo", 18090)

    assert excinfo.value.code == 1
    err = capsys.readouterr().err
    assert err.startswith("Error:")
    assert "host=" in err
    assert "server.host" in err
    assert "server.allowed_hosts" in err
    assert "Traceback (most recent call last)" not in err


def test_serve_refuses_zone_scoped_host_with_one_error_line(tmp_path):
    """serve() turns the zone-scoped host refusal into one Error: line (#227).

    No probe stub: an unowned zone-scoped host must exit 1 with one line
    rather than raising OSError from _pick_port. Run in a child with
    PYTHONPATH=src to match the operator's path.
    """
    path = tmp_path / "zone-host.yaml"
    path.write_text("server:\n  host: 'fe80::1%lo'\n  auth_token: tok\n")
    script = f"""\
from guaipeca.config import GuaipecaConfig
from guaipeca.mcp_sdk import http

class _Stub:
    pass

config = GuaipecaConfig.from_yaml({str(path)!r}, apply_env_token=False, validate_types=False)
http.serve(config, _Stub(), "fe80::1%lo", 18090)
"""
    env = dict(os.environ)
    src = str(PROJECT_ROOT / "src")
    env["PYTHONPATH"] = f"{src}{os.pathsep}{env['PYTHONPATH']}" if env.get("PYTHONPATH") else src
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )

    assert result.returncode == 1, result.stderr
    lines = [line for line in result.stderr.splitlines() if line.strip()]
    assert len(lines) == 1, result.stderr
    assert lines[0].startswith("Error:"), result.stderr
    assert "server.host" in lines[0]
    assert "fe80::1%lo" in lines[0]
    assert "server.allowed_hosts" in lines[0]
    assert "Traceback (most recent call last)" not in result.stderr


# ---- T6: a real server on ::1, with and without a token --------------------
#
# The defect is only observable end to end: a listener on ::1 that answers a
# real HTTP request. The child is the real ``serve`` (which is what
# ``run_http_sdk`` delegates to); only ``GuaipecaMCPServer``'s model load is
# patched out, exactly as ``test_graceful_shutdown.py`` does. On a host that
# has ``::1``, a child that does not come up is a *failure*: the sibling
# subprocess test skips there, which is how a probe regression stayed yellow.

_IPV6_SERVER_SCRIPT = """\
import sys
from pathlib import Path
sys.path.insert(0, str(Path({src!r}) / "src"))

from guaipeca.mcp_server import GuaipecaMCPServer

def _patched_init(self, config):
    self.config = config
def _patched_warmup(self):
    pass

GuaipecaMCPServer.__init__ = _patched_init
GuaipecaMCPServer._warmup_model = _patched_warmup

class FakeConfig:
    def __init__(self):
        self.server = type(
            "server",
            (),
            {{
                "auth_token": {token!r},
                "host": "::1",
                "port": {port},
                "max_body_size": 73400320,
                "allowed_origins": None,
                "allowed_hosts": None,
            }},
        )()

from guaipeca.mcp_sdk.http import serve

config = FakeConfig()
serve(config, GuaipecaMCPServer(config), "::1", {port})
"""


def _free_ipv6_loopback_port() -> int:
    """A port the kernel has just shown to be free on ``::1``."""
    with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as sock:
        sock.bind(("::1", 0))
        return sock.getsockname()[1]


def _start_ipv6_subprocess(port: int, auth_token: str | None) -> subprocess.Popen:
    script = _IPV6_SERVER_SCRIPT.format(
        src=str(PROJECT_ROOT), port=port, token=auth_token
    )
    return subprocess.Popen(
        [sys.executable, "-c", script],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def _wait_for_ipv6(port: int, timeout: float = 20.0) -> bool:
    """Whether a TCP connection to ``[::1]:port`` succeeds within ``timeout``."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("::1", port), timeout=1):
                return True
        except OSError:
            time.sleep(0.3)
    return False


def _stop_and_read(proc: subprocess.Popen) -> tuple[int | None, str]:
    """Terminate the child, then read its stderr (a pipe: read only after exit)."""
    if proc.poll() is None:
        proc.terminate()
    try:
        _, stderr_bytes = proc.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        _, stderr_bytes = proc.communicate(timeout=5)
    return proc.returncode, (stderr_bytes or b"").decode("utf-8", errors="replace")


def _http_get(port: int, path: str, headers: dict | None = None) -> tuple[int, str]:
    """One ``GET`` over a real socket to ``[::1]:port``; no proxy in the way."""
    request = f"GET {path} HTTP/1.1\r\nHost: [::1]:{port}\r\nConnection: close\r\n"
    for name, value in (headers or {}).items():
        request += f"{name}: {value}\r\n"
    request += "\r\n"
    with socket.create_connection(("::1", port), timeout=5) as sock:
        sock.sendall(request.encode("ascii"))
        chunks = []
        while True:
            data = sock.recv(65536)
            if not data:
                break
            chunks.append(data)
    raw = b"".join(chunks)
    head, _, body = raw.partition(b"\r\n\r\n")
    status = int(head.split(b" ", 2)[1])
    return status, body.decode("utf-8", errors="replace")


@requires_ipv6_loopback
@pytest.mark.parametrize("auth_token", [None, "tok"], ids=["no-token", "token"])
def test_ipv6_loopback_serve_starts_and_answers(auth_token):
    """C1: ``serve(host="::1")`` really listens and answers, token or not."""
    port = _free_ipv6_loopback_port()
    proc = _start_ipv6_subprocess(port, auth_token)
    try:
        if not _wait_for_ipv6(port):
            returncode, stderr = _stop_and_read(proc)
            pytest.fail(
                f"the ::1 server did not listen on port {port} within 20s "
                f"(exit={returncode}); child stderr:\n{stderr[-2000:]}"
            )

        status, body = _http_get(port, "/health")
        if auth_token is None:
            assert status == 200, body
            assert json.loads(body)["status"] == "ok", body
        else:
            # The token is enforced on this route too, and a correct token
            # answers: the auth-URL fix made this app buildable at all.
            assert status == 401, body
            assert json.loads(body) == {"error": "unauthorized"}, body
            status, body = _http_get(port, "/health", {"Authorization": "Bearer tok"})
            assert status == 200, body
            assert json.loads(body)["status"] == "ok", body
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
