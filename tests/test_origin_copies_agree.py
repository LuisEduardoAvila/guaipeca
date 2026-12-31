"""The Origin/Host/loopback copies, compared against each other (#211).

AC1 asks for one input matrix run through every MCP-side implementation:
``_origin_allowed`` (the runtime predicate), the ``allowed_origins`` /
``allowed_hosts`` lists ``_security_settings`` returns (through the pinned
SDK's own matcher, which is the only thing that makes a pattern list mean
something), the ``_matched_origin`` echo decision, and the status code
``_CorsMiddleware`` answers for the same Origin. Each row asserts that those
agree; a disagreement prints the row id, the input, both implementations and
both verdicts.

The matrix is the fifteen rows of #211 AC1's own enumeration, not a count
invented here: three loopback hostnames, IPv4 loopback, ``[::1]``, a private
LAN address, a public hostname, two wildcard binds, the five allowlist
entry-shape cases (trailing slash, padded, whitespace-only, empty entry,
absent Origin) and two Origin headers.

Two headers are the one row that cannot go through ``_origin_allowed``
(multi-header semantics are copy-specific by design and #211 names them out
of scope): ``_CorsMiddleware`` enforces all-must-match and the UI refuses any
request with more than one, so that row asserts each copy's own documented
semantics rather than equality.

The last test is the sentence AC4 adds: a POST whose Origin netloc differs
from the request's ``Host`` is refused even when both are loopback.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import pytest
from mcp.server.transport_security import TransportSecurityMiddleware
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from guaipeca.mcp_sdk.http import (
    _allowed_host_patterns,
    _allowed_origin_patterns,
    _CorsMiddleware,
    _is_wildcard_bind,
    _matched_origin,
    _security_settings,
)
from guaipeca.mcp_server import _is_non_loopback_host, _origin_allowed
from guaipeca.origin_policy import (
    LOOPBACK,
    LOOPBACK_AUTHORITIES,
    LOOPBACK_HOSTNAMES,
    WILDCARD,
    classify_bind,
    loopback_host_patterns,
    loopback_origin_patterns,
    parse_origin,
)
from guaipeca.ui.security import is_same_origin_post

LOOPBACK_ORIGIN = "http://localhost:3000"


@dataclass(frozen=True)
class _Row:
    """One matrix row, in the terms AC1 enumerates it."""

    id: str
    origins: tuple[str | None, ...]
    expected: tuple[bool, ...]
    allowed: tuple[str, ...] | None = None
    bind: str = "127.0.0.1"
    allowed_hosts: tuple[str, ...] | None = None
    wildcard: bool = False
    echo_origin: str | None = None
    expected_patterns: tuple[str, ...] | None = None
    expect_warning: bool = False
    per_copy_only: bool = False


ROWS = (
    _Row("M2-01-loopback-localhost", ("http://localhost:3000",), (True,)),
    _Row("M2-02-loopback-ip6-localhost", ("http://ip6-localhost:3000",), (True,)),
    _Row("M2-03-loopback-ip6-loopback", ("http://ip6-loopback:3000",), (True,)),
    _Row("M2-04-ipv4-loopback", ("http://127.0.0.1:8000",), (True,)),
    _Row("M2-05-ipv6-loopback", ("http://[::1]:8000",), (True,)),
    _Row("M2-06-private-lan", ("http://192.168.1.10:8000",), (False,)),
    _Row("M2-07-public-hostname", ("https://guaipeca.example.com",), (False,)),
    _Row(
        "M2-08-wildcard-ipv4-bind",
        (LOOPBACK_ORIGIN,),
        (True,),
        bind="0.0.0.0",
        allowed_hosts=("192.168.1.10", "192.168.1.10:*"),
        wildcard=True,
    ),
    _Row(
        "M2-09-wildcard-ipv6-bind",
        (LOOPBACK_ORIGIN,),
        (True,),
        bind="::",
        allowed_hosts=("192.168.1.10", "192.168.1.10:*"),
        wildcard=True,
    ),
    _Row(
        "M2-10-trailing-slash-entry",
        ("https://ui.example.com",),
        (True,),
        allowed=("https://ui.example.com/",),
        expected_patterns=("https://ui.example.com",),
    ),
    _Row(
        "M2-11-padded-entry",
        ("https://ui.example.com",),
        (True,),
        allowed=("  https://ui.example.com  ",),
        echo_origin="  https://ui.example.com  ",
        expected_patterns=("https://ui.example.com",),
    ),
    _Row(
        "M2-12-whitespace-only-entry",
        ("https://ui.example.com",),
        (False,),
        allowed=("   ",),
        expected_patterns=(),
        expect_warning=True,
    ),
    _Row(
        "M2-13-empty-entry",
        ("https://a.example", "https://b.example"),
        (True, False),
        allowed=("https://a.example", ""),
        expected_patterns=("https://a.example",),
    ),
    _Row("M2-14-absent-origin", (None,), (True,)),
    _Row(
        "M2-15-two-origin-headers",
        ("http://localhost:3000", "http://evil.example"),
        (),
        per_copy_only=True,
    ),
)


def _cors_response(origin_headers, allowed: list[str] | None):
    """``_CorsMiddleware`` alone, so the status is that copy's own answer."""

    async def ok(request):
        return PlainTextResponse("ok")

    app = _CorsMiddleware(
        Starlette(routes=[Route("/health", ok)]),
        auth_token=None,
        allowed_origins=allowed,
    )
    return TestClient(app).get("/health", headers=origin_headers)


def _settings(row: _Row, allowed: list[str] | None) -> TransportSecurityMiddleware:
    return TransportSecurityMiddleware(
        _security_settings(
            row.bind,
            allowed,
            list(row.allowed_hosts) if row.allowed_hosts is not None else None,
        )
    )


@pytest.mark.parametrize("row", ROWS, ids=[row.id for row in ROWS])
def test_every_mcp_copy_reaches_the_same_verdict(row: _Row, caplog):
    caplog.set_level(logging.WARNING)
    allowed = list(row.allowed) if row.allowed is not None else None
    sdk = _settings(row, allowed)

    if row.per_copy_only:
        # Two Origin headers: _CorsMiddleware is all-must-match, the UI refuses
        # any request with more than one. Both stay as they are (#211 Scope).
        response = _cors_response(
            [
                ("Origin", "http://localhost:3000"),
                ("Origin", "http://evil.example"),
            ],
            allowed,
        )
        assert response.status_code == 403, (
            f"{row.id}: _CorsMiddleware should answer 403 when any Origin is "
            f"refused, got {response.status_code}"
        )
        ui_headers = Headers(
            raw=[
                (b"origin", b"http://localhost:3000"),
                (b"origin", b"http://evil.example"),
            ]
        )
        assert is_same_origin_post(ui_headers) is False, (
            f"{row.id}: the UI should refuse more than one Origin header, "
            f"got {is_same_origin_post(ui_headers)!r}"
        )
        return

    if row.wildcard:
        assert classify_bind(row.bind) == WILDCARD, (
            f"{row.id}: classify_bind({row.bind!r}) should be {WILDCARD!r}, "
            f"got {classify_bind(row.bind)!r}"
        )
        assert _is_wildcard_bind(row.bind) is True, (
            f"{row.id}: _is_wildcard_bind({row.bind!r}) should be True"
        )
        expected_hosts = loopback_host_patterns() + list(row.allowed_hosts or ())
        actual_hosts = _allowed_host_patterns(
            row.bind, allowed, list(row.allowed_hosts) if row.allowed_hosts else None
        )
        assert actual_hosts == expected_hosts, (
            f"{row.id}: wildcard-bind Host list should be the shared loopback "
            f"seed plus the explicit entries; got {actual_hosts!r}"
        )

    for origin, expected in zip(row.origins, row.expected):
        candidate = "" if origin is None else origin
        predicate = _origin_allowed(candidate, allowed)
        sdk_verdict = sdk._validate_origin(origin)
        context = (
            f"{row.id}: origin={origin!r} allowed={allowed!r} bind={row.bind!r} "
            f"_origin_allowed={predicate!r} _validate_origin={sdk_verdict!r}"
        )

        assert predicate is sdk_verdict, f"the copies disagree -- {context}"
        assert predicate is expected, f"unexpected verdict -- {context}"

        status = _cors_response({} if origin is None else {"Origin": origin}, allowed).status_code
        expected_status = 200 if predicate else 403
        assert status == expected_status, (
            f"{context} _CorsMiddleware={status} (expected {expected_status}: "
            f"403 iff the predicate refuses)"
        )

        if predicate and allowed is not None:
            matched = _matched_origin(candidate, allowed)
            assert matched is not None, (
                f"an allowed origin must yield its matched entry -- {context} "
                f"_matched_origin=None"
            )

        if predicate and allowed is None and origin is not None:
            parsed = parse_origin(origin)
            netloc = parsed.netloc if parsed is not None else ""
            host_verdict = sdk._validate_host(netloc)
            assert host_verdict is True, (
                f"{context} _validate_host({netloc!r})={host_verdict!r}; a "
                f"loopback-default origin must have an accepted Host leg"
            )

    if row.expected_patterns is not None:
        actual_patterns = tuple(_allowed_origin_patterns(allowed))
        assert actual_patterns == row.expected_patterns, (
            f"{row.id}: allowed={allowed!r} produced patterns "
            f"{actual_patterns!r}, expected {row.expected_patterns!r}"
        )
    if row.expect_warning:
        warnings = [msg for msg in caplog.messages if "allowed_origins entry" in msg]
        assert warnings, (
            f"{row.id}: an entry that normalises to empty must warn; "
            f"captured {caplog.messages!r}"
        )

    if row.echo_origin is not None:
        matched = _matched_origin(row.echo_origin, allowed)
        assert matched == "https://ui.example.com", (
            f"{row.id}: _matched_origin({row.echo_origin!r}, {allowed!r}) = "
            f"{matched!r}; an origin the predicate allowed must yield the "
            f"normalised entry"
        )


def test_ui_accepts_an_https_same_origin_post():
    """The UI parses through the shared scheme set: https is an origin too.

    Observed through the UI check, so a change to ``ORIGIN_SCHEMES`` is visible
    on this surface as well as on ``_origin_allowed`` and the SDK patterns.
    """
    headers = Headers(
        raw=[(b"host", b"ui.example.com"), (b"origin", b"https://ui.example.com")]
    )
    assert is_same_origin_post(headers) is True


def test_ui_refuses_userinfo_and_a_non_http_scheme():
    """The UI's own refusals survive the shared parse (#211 AC4).

    Userinfo is refused by the UI itself (the parser exposes it rather than
    refusing it); a non-http(s) scheme is refused by the shared scheme set.
    """
    userinfo = Headers(
        raw=[(b"host", b"ui.example.com"), (b"origin", b"https://user:pw@ui.example.com")]
    )
    assert is_same_origin_post(userinfo) is False

    non_http = Headers(raw=[(b"host", b"ui.example.com"), (b"origin", b"ftp://ui.example.com")])
    assert is_same_origin_post(non_http) is False


def test_loopback_origin_with_a_different_host_netloc_is_refused():
    """#211 AC4: netloc-equals-Host is still the UI's rule, ports included.

    Both sides are loopback, so the loopback predicate is not what decides:
    the request's ``Origin`` names a different authority from its ``Host``.
    """
    assert classify_bind("127.0.0.1") == LOOPBACK

    accepted = Headers(
        raw=[(b"host", b"127.0.0.1:8000"), (b"origin", b"http://127.0.0.1:8000")]
    )
    assert is_same_origin_post(accepted) is True

    refused = Headers(
        raw=[(b"host", b"127.0.0.1:8000"), (b"origin", b"http://127.0.0.1:9000")]
    )
    assert is_same_origin_post(refused) is False


def test_every_loopback_hostname_reaches_the_predicate_and_the_sdk_patterns():
    """One loopback seed: an alias cannot move only one layer (#211 AC1).

    ``LOOPBACK_HOSTNAMES`` is derived from ``LOOPBACK_AUTHORITIES``. On the
    pre-fix structure the two were independent literals, so adding a hostname
    to ``LOOPBACK_HOSTNAMES`` alone left the predicate accepting it while the
    SDK pattern lists did not -- and the suite stayed green. The subset check
    below reddens for that edit; the per-hostname checks pin that the single
    source reaches both the runtime predicate and the SDK matcher.
    """
    assert set(LOOPBACK_HOSTNAMES) <= set(LOOPBACK_AUTHORITIES)
    sdk = TransportSecurityMiddleware(_security_settings("127.0.0.1", None))
    for hostname in LOOPBACK_HOSTNAMES:
        assert classify_bind(hostname) == LOOPBACK, hostname
        assert f"http://{hostname}:*" in loopback_origin_patterns(), hostname
        assert f"{hostname}:*" in loopback_host_patterns(), hostname
        assert sdk._validate_origin(f"http://{hostname}:3000") is True, hostname


@pytest.mark.parametrize(
    "host",
    [
        "127.0.0.1",
        "127.0.0.2",
        "::1",
        "0.0.0.0",
        "::",
        "192.168.1.10",
        "example.com",
        "",
    ],
)
def test_bind_refusal_agrees_with_the_shared_classifier(host):
    """The bind refusal's own IP branch answers as ``classify_bind`` does (#211 F2).

    AC6's counted ``import ipaddress`` clause forbids full delegation (see the
    F2 note in the PR body's Known limits), so the IP branch stays written
    twice; this pins the two copies to one verdict. A change to either IP
    branch that the other does not follow reddens here instead of drifting
    silently.
    """
    assert _is_non_loopback_host(host) == (classify_bind(host) != LOOPBACK), host


def test_https_loopback_origin_is_in_the_sdk_pattern_list():
    """AC3's scheme rule is observable on the pattern-list call site.

    With ``ORIGIN_SCHEMES = ("http",)`` this assertion fails, so the
    pattern-list leg has a committed witness alongside the predicate
    (``test_loopback_origins_allowed``) and the UI
    (``test_ui_accepts_an_https_same_origin_post``).
    """
    assert "https://localhost:*" in _allowed_origin_patterns(None)


def test_cors_middleware_accepts_an_https_loopback_origin():
    """AC3's scheme rule is observable on the ``_CorsMiddleware`` call site.

    The https loopback Origin with no allowlist answers 200; under
    ``ORIGIN_SCHEMES = ("http",)`` it answers 403, which is the fourth leg.
    """
    response = _cors_response({"Origin": "https://localhost:3000"}, None)
    assert response.status_code == 200
