"""One rule book for the loopback, Origin and Host policy (#211).

Four call sites answer the same two questions -- "is this bind/hostname
loopback?" and "what is the normalised spelling of this origin?" -- and each
one used to carry its own copy of the answer:

- the runtime predicate ``mcp_server._origin_allowed``;
- ``mcp_sdk.http._allowed_origin_patterns`` / ``_matched_origin``, which turn
  the same configuration into the SDK's literal match patterns and the
  ``Access-Control-Allow-Origin`` echo;
- ``mcp_sdk.http._allowed_host_patterns``, which derives the Host list;
- ``ui.security.is_same_origin_post``, which parses an Origin for the UI.

This module is stdlib-only and imports nothing from ``guaipeca``: it is the
leaf the other modules may depend on, never the other way round. It holds the
*rule* (which authorities are loopback, how an origin is normalised, what the
scheme set is), not the response shapes. Each caller keeps its own decisions --
403 versus 421, the ACAO echo, the UI's ``Origin: null`` and netloc rules.

The loopback spellings are one tuple on purpose: :data:`LOOPBACK_HOSTNAMES` is derived
from :data:`LOOPBACK_AUTHORITIES`, and the SDK's Origin and Host patterns are
built from that same tuple. That derivation governs *spellings* -- one alias
edit moves every copy -- and says nothing about *addresses*: the predicate's
accept set is the tuple's three hostnames plus all 16,777,216 addresses of
``127.0.0.0/8`` plus ``::1``, while both SDK lists name literals. The two legs
agree on every spelling the tuple names and disagree on every loopback address
it does not, which is what :func:`canonicalise_origin` bridges: it maps an
accepted loopback authority onto :data:`CANONICAL_LOOPBACK_HOST`, so the SDK's
literal list accepts the whole set when its caller supplies that value -- on
the guarded paths and only with no ``server.allowed_origins``, see
``mcp_sdk.http._CorsMiddleware`` (#300).
"""

from __future__ import annotations

import ipaddress
import urllib.parse
from typing import NamedTuple

# URL schemes an Origin may carry. One set, because the runtime predicate's
# parse and the SDK's pattern derivation have to agree on what an origin is.
ORIGIN_SCHEMES: tuple[str, ...] = ("http", "https")

# The one loopback seed, as an authority is spelled: an IPv6 literal in
# brackets, hostnames as themselves, no port. Both SDK pattern lists and the
# hostname predicate below are derived from this tuple, so a new alias is one
# edit by construction.
LOOPBACK_AUTHORITIES: tuple[str, ...] = (
    "localhost",
    "127.0.0.1",
    "[::1]",
    "ip6-localhost",
    "ip6-loopback",
)

# The one canonical loopback spelling a loopback origin is rewritten to before
# the SDK's literal matcher compares it. Written as a constant, not derived, so
# the name says what it is; that it is a member of :data:`LOOPBACK_AUTHORITIES`
# is pinned by tests/test_origin_loopback_range.py, which is what makes both SDK
# pattern lists contain it by construction (#300).
CANONICAL_LOOPBACK_HOST: str = "127.0.0.1"


def _authority_is_ip_literal(authority: str) -> bool:
    """Whether an authority-spelled loopback entry is an IP literal."""
    try:
        ipaddress.ip_address(authority.strip("[]"))
    except ValueError:
        return False
    return True


# The hostname spellings of the same set: every authority that is not an IP
# literal. Derived rather than typed twice, so no copy can split on an alias
# (#211 AC1). A *spelling* set: whether a host is a loopback address is
# :func:`classify_bind`'s answer, never membership in this tuple.
LOOPBACK_HOSTNAMES: tuple[str, ...] = tuple(
    authority
    for authority in LOOPBACK_AUTHORITIES
    if not _authority_is_ip_literal(authority)
)

# classify_bind() results. Strings, not an enum: the callers compare them and
# nothing serialises them.
LOOPBACK = "loopback"
WILDCARD = "wildcard"
EXPOSED = "exposed"


class ParsedOrigin(NamedTuple):
    """The parts of an Origin header the callers decide with.

    ``hostname`` is lowercased and unbracketed by ``urlsplit``; ``username``
    and ``password`` are the userinfo fields, exposed rather than refused here
    because the UI refuses userinfo itself and the MCP predicate does not.
    """

    scheme: str
    hostname: str | None
    netloc: str
    username: str | None
    password: str | None


def classify_bind(host: object) -> str:
    """Classify ``host`` as ``LOOPBACK``, ``WILDCARD`` or ``EXPOSED``.

    The one loopback classification in ``src/``. A total predicate: it never
    raises, and a non-string or empty value is ``EXPOSED`` -- the conservative
    direction, because the caller is deciding whether an unauthenticated bind
    is safe to serve.

    A name in :data:`LOOPBACK_HOSTNAMES` is loopback. An IP literal is
    loopback when ``ipaddress`` says ``is_loopback`` and a wildcard when it
    says ``is_unspecified`` (``0.0.0.0`` / ``::`` bind every interface).
    Anything else -- including a non-IP hostname, which is not resolved here --
    is exposed.
    """
    if not isinstance(host, str):
        return EXPOSED
    normalised = host.strip().lower()
    if not normalised:
        return EXPOSED
    try:
        address = ipaddress.ip_address(normalised)
    except ValueError:
        return LOOPBACK if normalised in LOOPBACK_HOSTNAMES else EXPOSED
    if address.is_loopback:
        return LOOPBACK
    if address.is_unspecified:
        return WILDCARD
    return EXPOSED


def loopback_origin_patterns() -> list[str]:
    """The SDK's Origin patterns for the loopback default, a fresh list.

    An entry ending in ``:*`` matches ``<prefix><any port>``; a bare loopback
    host with no port is therefore not covered by the port patterns, so both
    spellings are listed. Derived from :data:`LOOPBACK_AUTHORITIES`, so every
    spelling the tuple names is covered in both forms and a new alias is one
    edit. A loopback address the tuple does not name -- any of
    ``127.0.0.0/8`` other than ``127.0.0.1`` -- is not an entry here; it
    reaches this list only through :func:`canonicalise_origin` (#300).
    """
    patterns = [
        f"{scheme}://{authority}:*"
        for authority in LOOPBACK_AUTHORITIES
        for scheme in ORIGIN_SCHEMES
    ]
    patterns.extend(
        f"{scheme}://{authority}"
        for authority in LOOPBACK_AUTHORITIES
        for scheme in ORIGIN_SCHEMES
    )
    return patterns


def loopback_host_patterns() -> list[str]:
    """The SDK's Host-header patterns for the loopback default, a fresh list.

    The ``:*`` arm matches any port; the bare form is the Host header a client
    sends for a default-port origin. Derived from :data:`LOOPBACK_AUTHORITIES`
    so the Host list and the Origin list share one spelling set; the Host list
    is wider in practice because the caller appends the bind's own address
    (``mcp_sdk.http._allowed_host_patterns``), which is how a ``127.0.0.2`` bind
    accepts its own Host header today (#211).
    """
    patterns: list[str] = []
    for authority in LOOPBACK_AUTHORITIES:
        patterns.append(f"{authority}:*")
        patterns.append(authority)
    return patterns


def normalise_origin(origin: str) -> str:
    """The one whitespace and trailing-slash rule for an origin or allowlist entry.

    ``_origin_allowed``, ``_allowed_origin_patterns`` and ``_matched_origin``
    all compare origins through this function; a second ``strip``/``rstrip``
    copy is the divergence #211 exists to remove.
    """
    return origin.strip().rstrip("/")


def parse_origin(origin: str) -> ParsedOrigin | None:
    """Parse an Origin header, or ``None`` when it is not an http(s) origin.

    A malformed value (``urlsplit`` raises ``ValueError``) and a non-http(s)
    scheme are both ``None``: an origin the policy could never accept. The
    caller still decides what ``None`` means for its surface.
    """
    try:
        parsed = urllib.parse.urlsplit(origin)
        if parsed.scheme not in ORIGIN_SCHEMES:
            return None
        return ParsedOrigin(
            scheme=parsed.scheme,
            hostname=parsed.hostname,
            netloc=parsed.netloc,
            username=parsed.username,
            password=parsed.password,
        )
    except ValueError:
        return None


def canonicalise_origin(origin: str) -> str:
    """``origin`` with a loopback authority rewritten to the canonical spelling.

    Identity -- byte-identical -- for every input this rule does not own: a
    value :func:`parse_origin` refuses, an empty host, and any host
    :func:`classify_bind` does not answer :data:`LOOPBACK` for. That is what
    keeps the SDK leg's accept set unchanged for non-loopback inputs: a refused
    origin is never rewritten.

    The scheme and the port are preserved; userinfo and any path are dropped,
    because a canonical authority cannot carry either. A port ``urlsplit``
    cannot read (``http://localhost:abc``) leaves the value untouched -- the
    function is total and never raises, because its caller is a pre-routing
    middleware.

    The caller is ``guaipeca.mcp_sdk.http._CorsMiddleware``, and only after its
    own predicate accepted the *raw* value: the SDK's matcher compares literals,
    so a loopback address the pattern list does not enumerate can only reach it
    in this one spelling (#300).
    """
    parsed = parse_origin(origin)
    if parsed is None:
        return origin
    host = (parsed.hostname or "").lower()
    if not host or classify_bind(host) != LOOPBACK:
        return origin
    try:
        port = urllib.parse.urlsplit(origin).port
    except ValueError:
        return origin
    authority = CANONICAL_LOOPBACK_HOST if port is None else f"{CANONICAL_LOOPBACK_HOST}:{port}"
    return f"{parsed.scheme}://{authority}"
