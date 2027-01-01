"""HTTP transport for the SDK-backed MCP server (Phase 4 of the migration).

Serves one Starlette app under uvicorn::

    /mcp                    Streamable HTTP, both protocol eras
    /health                 liveness probe (unauthenticated only when no
                            server.auth_token is set - it returns 401 once one
                            is, see ``_health`` and
                            tests/test_mcp_sdk_http.py::test_health_requires_auth_when_configured)
    /tools                  tool listing (convenience endpoint)
    /download/{c}/{f}       file download
    DELETE /documents       delete an uploaded file
    /sse, /messages         legacy SSE transport (GET stream + POST messages)

The SDK owns everything MCP-shaped — session handling, protocol-version
routing (handshake vs 2026-07-28 stateless requests), JSON parsing, the
request-body limit and DNS-rebinding protection. This module wires the
existing ``GuaipecaMCPServer`` into it and re-implements only what the SDK has
no equivalent for. The legacy SSE transport is served by the SDK's own
``MCPServer.sse_app()``, built around this module's low-level server (see
:func:`_build_sse_app`); its two routes are merged into the app below so the
same CORS wrapper applies.

Security notes
--------------
* Origin policy keeps the PR #23 behaviour: no Origin is allowed (curl, CLI,
  non-browser clients), otherwise only loopback origins unless
  ``server.allowed_origins`` is a non-empty list, which then becomes an exact
  allowlist. See :func:`_security_settings`.
* Auth needs BOTH ``auth=AuthSettings(...)`` and ``token_verifier``: the SDK
  wraps the route in RequireAuthMiddleware whenever a verifier is present, but
  only installs the BearerAuthBackend that can validate it when ``auth`` is
  also set - a verifier on its own 401s every request. OAuth discovery routes
  appear only when ``auth_server_provider`` is passed, which we do not.
* The SSE routes are built by ``MCPServer.sse_app()``, outside the SDK's auth
  configuration (which covers ``/mcp`` only), so they bypass that wrapper.
  :func:`_guard_asgi` re-applies the same Bearer check as the custom routes
  before merging them; without it a token-protected server would expose
  ``/sse`` and ``/messages`` unauthenticated.
* Host validation applies to every route through one outer
  :class:`_HostMiddleware` that reuses the SDK's own matcher: without it the
  SDK would guard only the routes it builds itself, and the custom routes
  would answer any Host header (issue #59). The Origin arm stays with
  :class:`_CorsMiddleware`.
"""

from __future__ import annotations

import asyncio
import errno
import ipaddress
import logging
import mimetypes
import socket
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.transport_security import TransportSecurityMiddleware, TransportSecuritySettings
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from guaipeca import __version__, layout, origin_policy
from guaipeca.config import _zone_scoped_host_error
from guaipeca.logging_utils import _escape_control_bytes
from guaipeca.mcp_server import _is_non_loopback_host, _origin_allowed, _sanitise_write_result
from guaipeca.token_compare import HEADER_ENCODING, compare_token, encode_secret
from guaipeca.uploads import _is_reserved_name

from .tools import build_server

if TYPE_CHECKING:  # pragma: no cover - typing only

    from guaipeca.config import GuaipecaConfig
    from guaipeca.mcp_server import GuaipecaMCPServer

__all__ = [
    "DEFAULT_MAX_BODY_SIZE",
    "TransportSecuritySettings",
    "_HmacTokenVerifier",
    "_allowed_host_patterns",
    "_allowed_origin_patterns",
    # Private by naming convention, listed here because the test suite imports
    # them directly to exercise the Bearer comparison in isolation (#43).
    "_check_bearer",
    "_escape_control_bytes",
    "_interface_host_candidates",
    "_is_wildcard_bind",
    "_security_settings",
    "_validate_allowed_hosts",
    "build_app",
    "serve",
]

logger = logging.getLogger(__name__)

_TRANSPORT_SECURITY_LOGGER = "mcp.server.transport_security"
_HOST_WARNING_INTERVAL_SECONDS = 60.0


class _TransportLogFilter(logging.Filter):
    """Sanitise and rate-limit the SDK's transport-security warnings.

    The SDK logs the raw Host/Origin value on every rejection, before auth.
    Escape the final formatted message so no handler or formatter can emit
    terminal control bytes, then allow one WARNING per category per interval
    so rotating invalid Hosts cannot flood the log.
    """

    def __init__(self, interval: float = _HOST_WARNING_INTERVAL_SECONDS) -> None:
        super().__init__()
        self._interval = interval
        self._last_emitted: dict[str, float] = {}
        self._lock = threading.Lock()

    def reset(self) -> None:
        with self._lock:
            self._last_emitted.clear()

    @staticmethod
    def _category(message: str) -> str:
        if message.startswith("Invalid Host header"):
            return "invalid-host"
        if message.startswith("Invalid Origin header"):
            return "invalid-origin"
        if message.startswith("Missing Host header"):
            return "missing-host"
        return "other"

    def filter(self, record: logging.LogRecord) -> bool:
        message = _escape_control_bytes(record.getMessage())
        record.msg = message
        record.args = ()
        if record.levelno < logging.WARNING:
            return True
        category = self._category(message)
        now = time.monotonic()
        with self._lock:
            last = self._last_emitted.get(category)
            if last is not None and now - last < self._interval:
                return False
            self._last_emitted[category] = now
        return True


_TRANSPORT_LOG_FILTER = _TransportLogFilter()


def _install_transport_log_filter() -> None:
    sdk_logger = logging.getLogger(_TRANSPORT_SECURITY_LOGGER)
    if _TRANSPORT_LOG_FILTER not in sdk_logger.filters:
        sdk_logger.addFilter(_TRANSPORT_LOG_FILTER)


_install_transport_log_filter()

# Default request-body cap, mirrors config.ServerConfig.max_body_size (70MB).
# Used only when a duck-typed config omits the attribute.
DEFAULT_MAX_BODY_SIZE = 73400320

# Origin and Host patterns for the loopback default are derived in
# ``guaipeca.origin_policy`` from one authority set, so the runtime predicate
# and the SDK's matchers cannot disagree about a loopback spelling (#211).


def _allowed_origin_patterns(allowed_origins: list[str] | None) -> list[str]:
    """Translate ``server.allowed_origins`` into the SDK's match patterns.

    ``None`` keeps today's loopback default (see ``_origin_allowed``); a
    non-empty list is an exact-match allowlist and also replaces the loopback
    default, exactly as ``_origin_allowed`` does.

    Raises:
        ValueError: when an entry contains ``*``: matching is exact string
            comparison, so a wildcard would never match and the
            misconfiguration would be silent (#37).
    """
    if not allowed_origins:
        return origin_policy.loopback_origin_patterns()
    # The old policy ignored a trailing "/". ``_origin_allowed`` compares raw
    # strings, so normalise here through the same rule.
    patterns: list[str] = []
    for entry in allowed_origins:
        normalised = origin_policy.normalise_origin(entry)
        if not normalised:
            # #79: an entry that normalises to empty is a configuration
            # mistake; name it instead of dropping it silently.
            logger.warning(f"ignoring empty server.allowed_origins entry {entry!r}")
            continue
        if "*" in normalised:
            raise ValueError(
                f"server.allowed_origins entry {entry!r} contains '*'. Origin "
                f"matching is exact, so a wildcard would never match; list each "
                f"origin explicitly (including any port)."
            )
        patterns.append(normalised)
    return patterns


# URL schemes an entry might carry by mistake. Closed on purpose: a heuristic
# ("the first token before ':' looks like a scheme") would misroute 'host:' and
# 'host:8090:*' into the scheme message.
_HOST_ENTRY_SCHEMES = frozenset({"http", "https", "ws", "wss", "ftp", "ftps", "unix", "tls", "ssl"})


def _bare_ipv6_error(key: str, entry: str, stripped: str) -> ValueError:
    """The one message for an unbracketed IPv6 literal, with the repair."""
    return ValueError(
        f"{key} entry {entry!r} is a bare IPv6 literal. Host headers "
        f"carry IPv6 addresses in brackets; write "
        f"'[{stripped}]' (or '[{stripped}]:port')."
    )


def _zone_scoped_error(key: str, entry: str, stripped: str) -> ValueError:
    """The message for an entry carrying an IPv6 zone id (``%eth0``).

    Deliberately prints no repair: both spellings are unusable, so a
    bracketed suggestion here would be a dead entry that passes startup and
    then answers 421 to every request — the #135 failure mode. The entry has
    to name a different value, which only the operator can choose.
    """
    # Cut the scope at the closing bracket or the port, so the message names
    # the zone ('eth0') rather than 'eth0]' or 'eth0:8090'.
    zone = stripped.split("%", 1)[1]
    zone = zone.split("]", 1)[0].split(":", 1)[0]
    named = repr(f"%{zone}") if zone else "the '%' suffix"
    return ValueError(
        f"{key} entry {entry!r} carries an IPv6 zone id ({named}): a scope "
        f"suffix naming a local interface, not part of a Host header. A "
        f"client never sends one, so this entry could never match. List the "
        f"address without the zone, or the host name clients use."
    )


def _is_host_port(text: str) -> bool:
    """Whether ``text`` really is the ``host:port`` pair a ``:*`` sits after.

    Splitting at the last ':' is only meaningful when what follows is a port
    number and the rest is a single host. An IPv6-shaped base fails this —
    '2001:db8' (last group is not a port), '2001:db8:' (empty last group),
    '::1' (colons left in the host part) — and so does a zone id. Checked
    without parsing, so an incomplete literal still counts.
    """
    host, _, port = text.rpartition(":")
    return bool(host) and ":" not in host and port.isdigit()


def _validate_allowed_hosts(
    allowed_hosts: list[str] | None, *, key: str = "server.allowed_hosts"
) -> list[str]:
    """Normalise an allowed-hosts list and refuse entries that could never match.

    An entry is an exact Host header value: host and port only. A scheme
    would never match (the Host header carries none), and the SDK's matcher
    understands exactly one wildcard — a trailing ``:*`` matching any port —
    so any other ``*`` is a silent misconfiguration and is refused at
    startup, the way :func:`_allowed_origin_patterns` refuses a ``*`` origin
    (#37). Entries are stripped; one that is empty after stripping is named
    and skipped (#79 precedent). There is no case-folding: the SDK compares
    the exact header bytes.

    These further shapes, which could never equal a Host header value, are
    refused by the same rule: a path; a known scheme word followed by a
    non-numeric tail (``https:example.com``); an empty port; a port combined
    with the ``:*`` wildcard; and a malformed bracketed IPv6 entry. A known
    scheme word followed by digits is a legal ``host:port`` and stays accepted
    (``https:8090``); what separates the two is the tail, not the absence of
    ``//``. An IPv6 entry is accepted only in brackets
    (``[addr]``, ``[addr]:*``, ``[addr]:port``), because that is the form a
    Host header carries; a bare literal is refused rather than rewritten,
    so the enforced entry is always the text the config file contains. An
    entry carrying a zone id (``fe80::1%eth0``, ``[fe80::1%eth0]``) is
    refused in both spellings, for the same reason: a scope suffix names a
    local interface, which a Host header never carries, so neither form
    could ever match and no bracketed repair is offered. An entry is not
    parsed as a URL, so a shape outside this list — an unknown
    ``word:word``, a non-numeric port, or a leading dot — is still accepted
    verbatim and still never matches.

    *key* names the config field in messages; it defaults to
    ``server.allowed_hosts`` so existing callers and text are unchanged. The
    browser UI passes ``ui.allowed_hosts``.

    Returns:
        The cleaned entries; an empty list when nothing is allowed.

    Raises:
        ValueError: when an entry is not a string, or carries a scheme tail
            that is not numeric, a path, an empty port, a ``*`` that is not a
            trailing ``:*``, a port together with ``:*``, malformed brackets,
            a zone id, or a bare IPv6 literal (the message shows the bracketed
            form), naming the key and the entry.
    """
    if not allowed_hosts:
        return []
    entries: list[str] = []
    for entry in allowed_hosts:
        if not isinstance(entry, str):
            raise ValueError(
                f"{key} entry {entry!r} is not a string (got "
                f"{type(entry).__name__}). Entries are Host header values: "
                f"a host name or IP address with an optional port."
            )
        stripped = entry.strip()
        if not stripped:
            logger.warning(f"ignoring empty {key} entry {entry!r}")
            continue
        if "://" in stripped:
            raise ValueError(
                f"{key} entry {entry!r} carries a scheme. Host "
                f"entries are exact Host header values (host and port only, "
                f"no scheme); the scheme would never match."
            )
        if "/" in stripped:
            raise ValueError(
                f"{key} entry {entry!r} carries a path. Host entries are "
                f"exact Host header values (host and port only); the request "
                f"path never appears in the Host header."
            )
        # A scheme written without '//' ('https:host'). The closed set is
        # deliberate: a "first token then colon" heuristic would misroute
        # 'host:' and 'host:8090:*' into this message. A digit remainder is
        # a host literally named like a scheme plus a port ('https:8090'),
        # which a Host header can carry, so it stays accepted.
        scheme = stripped.split(":", 1)[0].lower()
        if ":" in stripped and scheme in _HOST_ENTRY_SCHEMES:
            remainder = stripped.split(":", 1)[1]
            if remainder != "*" and not remainder.isdigit():
                raise ValueError(
                    f"{key} entry {entry!r} carries a scheme "
                    f"({scheme!r}). Host entries are exact Host header values "
                    f"(host and port only, no scheme); the scheme would never "
                    f"match."
                )
        # A zone id ('fe80::1%eth0') is accepted by ipaddress but is not part
        # of a Host header in either spelling: bare, it lands in the IPv6
        # branch and gets a bracketed "repair" the bracket branch accepts;
        # bracketed, it lands in the bracket branch and is accepted outright.
        # Both would pass startup and answer 421 to every request (#135), so
        # the suffix is refused here, before the IPv6 rules can see it.
        if "%" in stripped:
            raise _zone_scoped_error(key, entry, stripped)
        if "[" in stripped or "]" in stripped:
            close = stripped.find("]")
            rest = stripped[close + 1 :] if stripped.startswith("[") and close > 1 else None
            inner = stripped[1:close] if close > 0 else ""
            valid_rest = (
                rest == ""
                or rest == ":*"
                or (rest is not None and rest.startswith(":") and rest[1:].isdigit())
            )
            if rest is None or "[" in inner or "]" in rest or not valid_rest:
                raise ValueError(
                    f"{key} entry {entry!r} has malformed brackets. An IPv6 "
                    f"entry is written '[addr]', '[addr]:*' or '[addr]:port'."
                )
            if "*" in inner:
                raise ValueError(
                    f"{key} entry {entry!r} contains '*'. The matcher "
                    f"understands only a trailing ':*' wildcard (any port); "
                    f"list each host explicitly, with a port when it is not "
                    f"the default."
                )
            # Only a host that looks like an attempted IPv6 literal is
            # validated here. A plain bracketed name ('[foo]') was accepted
            # before this change and stays accepted: refusing it would be a
            # new rejection, not a restoration of the pre-PR rule.
            if ":" in inner:
                try:
                    ipaddress.IPv6Address(inner)
                except ValueError:
                    raise ValueError(
                        f"{key} entry {entry!r} brackets a host that is not "
                        f"an IPv6 address. An IPv6 entry is written "
                        f"'[addr]', '[addr]:*' or '[addr]:port'."
                    ) from None
            entries.append(stripped)
            continue
        if "*" in stripped:
            if not stripped.endswith(":*"):
                raise ValueError(
                    f"{key} entry {entry!r} contains '*'. The "
                    f"matcher understands only a trailing ':*' wildcard (any "
                    f"port); list each host explicitly, with a port when it is "
                    f"not the default."
                )
            base = stripped[:-2]
            if not base or "*" in base:
                raise ValueError(
                    f"{key} entry {entry!r} is not a valid "
                    f"'<host>:*' wildcard: the part before ':*' must be a "
                    f"plain host."
                )
            if ":" in base:
                # A base with an IPv6 shape is not 'host:port', so the rsplit
                # repair below would be meaningless — and circular, because
                # the text it produced ('2001:db8:*', ':*') is itself
                # refused. State the rule instead of printing a dead entry.
                if not _is_host_port(base):
                    raise ValueError(
                        f"{key} entry {entry!r} combines a port with the ':*' "
                        f"wildcard, which is contradictory: the wildcard "
                        f"already stands for any port. The part before it is "
                        f"not a host-and-port pair, so there is no exact-port "
                        f"spelling of it. An IPv6 entry is written in brackets, "
                        f"with the port (or the wildcard) after the bracket."
                    )
                host_part = base.rsplit(":", 1)[0]
                raise ValueError(
                    f"{key} entry {entry!r} combines a port with the ':*' "
                    f"wildcard, which is contradictory: the wildcard already "
                    f"stands for any port. Write {base!r} for that exact port, "
                    f"or {host_part + ':*'!r} for any port."
                )
            entries.append(stripped)
            continue
        if stripped.endswith(":"):
            # '::' and 'fe80::' also end with ':', but they are bare IPv6
            # literals, not empty-port typos. A successful address parse wins
            # over the empty-port diagnosis so the repair names the bracketed
            # form (D2). Anything else keeps the empty-port message
            # ('host:', 'host:80:').
            try:
                ipaddress.IPv6Address(stripped)
            except ValueError:
                raise ValueError(
                    f"{key} entry {entry!r} ends with an empty port. Write the "
                    f"host alone, or host:port with a port number."
                ) from None
            raise _bare_ipv6_error(key, entry, stripped)
        if stripped.count(":") > 1:
            # No brackets (handled above) and more than one colon. Only an
            # actual IPv6 literal gets the bracketing hint; anything else is
            # an extra port or a typo, and a bracketed "repair" for it would
            # be a dead entry that could never match.
            try:
                ipaddress.ip_address(stripped)
            except ValueError:
                raise ValueError(
                    f"{key} entry {entry!r} has more than one ':' outside "
                    f"brackets — an extra port, or an address missing its "
                    f"brackets."
                ) from None
            raise _bare_ipv6_error(key, entry, stripped)
        entries.append(stripped)
    return entries


def _is_wildcard_bind(host: str) -> bool:
    """Whether ``host`` is an unspecified-address wildcard bind (``0.0.0.0``/``::``).

    The classification is :func:`guaipeca.origin_policy.classify_bind`, which
    uses ``ipaddress``'s ``is_unspecified``: True for ``0.0.0.0`` and ``::``
    and False for ``::1``, which the old ``startswith("::")`` prefix test
    wrongly treated as a wildcard (issue #59). A hostname is not a wildcard: it
    binds whatever it resolves to.

    A total predicate: a non-string host is not a wildcard and returns
    ``False`` rather than raising. The type error belongs to the caller that
    read the value from config (``build_app``), not to this predicate.
    """
    return origin_policy.classify_bind(host) == origin_policy.WILDCARD


def _derived_loopback_only(addresses: list[str]) -> bool:
    """Whether every derived address is loopback (an empty list counts).

    Only the wildcard-bind warning uses this. An empty list counts because
    nothing was derived: the enforced allowlist is the shared loopback Host
    patterns plus any ``server.allowed_origins`` hostname, so the derived part
    is loopback only (issue #137).
    """
    if not addresses:
        return True
    return all(ipaddress.ip_address(address).is_loopback for address in addresses)


def _interface_host_candidates() -> list[str]:
    """The host's own IP addresses, as Host-header candidates (issue #59).

    A wildcard bind has no Host form of its own, so the allowlist must name
    the addresses a client actually connects to. stdlib
    ``socket.getaddrinfo(socket.gethostname(), None)`` covers the primary
    names; psutil, when importable (precedent: ``embedding.py``), covers the
    interfaces it enumerates.

    Best effort: enumeration can fail in a stripped-down container, and a
    startup failure here would break a deployment whose config is otherwise
    valid — so whatever is found is returned and nothing is raised. Only
    parseable addresses survive (``getaddrinfo`` can report junk families),
    an IPv6 ``%zone`` suffix is stripped (the Host header never carries
    one), and the result is de-duplicated in order.
    """
    candidates: list[str] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None):
            candidates.append(info[4][0])
    except Exception as exc:
        # Exception, not (OSError, gaierror): enumeration is best effort and
        # must never abort startup (the design gate says derive-and-warn, not
        # refuse). Review found two escapes from the narrower tuple:
        # UnicodeError for an over-length hostname label, and psutil.Error
        # (a sibling of OSError, not a subclass).
        logger.warning(
            "could not enumerate this host's addresses for the wildcard-bind "
            "Host allowlist (%s); if clients connect through an address not "
            "listed here, add it to server.allowed_hosts",
            type(exc).__name__,
        )
    try:
        import psutil
    except ImportError:
        # Genuinely absent: the documented fallback case. The wildcard-bind
        # warning below carries the operator-facing message; no log here.
        psutil = None
    except Exception as exc:
        # A broken/partial install, a shadowing psutil.py on sys.path, or an
        # OSError from a missing shared library. Best effort, like the
        # getaddrinfo and net_if_addrs guards above: log and carry on (#137).
        psutil = None
        logger.warning(
            "could not import psutil (%s: %s); the wildcard-bind Host "
            "derivation falls back to socket.getaddrinfo",
            type(exc).__name__,
            exc,
        )
    if psutil is not None:
        try:
            for addresses in psutil.net_if_addrs().values():
                for address in addresses:
                    if address.family in (socket.AF_INET, socket.AF_INET6) and address.address:
                        candidates.append(address.address)
        except Exception as exc:
            logger.warning(
                "could not enumerate network interfaces via psutil (%s); "
                "falling back to the addresses already found",
                type(exc).__name__,
            )
    parseable: list[str] = []
    for candidate in candidates:
        clean = candidate.split("%", 1)[0]
        try:
            ipaddress.ip_address(clean)
        except ValueError:
            continue
        if clean not in parseable:
            parseable.append(clean)
    return parseable


# #77: a serialised origin is scheme://host[:port]; a browser emits at most a
# few hundred bytes, so 2048 is a generous cap for anything legitimate.
_MAX_ORIGIN_BYTES = 2048


def _origin_is_well_formed(origin: str) -> bool:
    """Whether an Origin value could have come from a browser (#77).

    Control bytes below 0x21 (and DEL, 0x7F) would let a hand-built request
    smuggle header bytes into an echoed ACAO, and a serialised origin never
    approaches 2048 bytes. The header arrived latin-1-decoded (one character
    per wire byte), so ``ord`` and ``len`` are byte checks.
    """
    if len(origin) > _MAX_ORIGIN_BYTES:
        return False
    return not any(ord(char) < 0x21 or ord(char) == 0x7F for char in origin)


def _matched_origin(origin: str, allowed_origins: list[str] | None) -> str | None:
    """The allowlist entry ``origin`` matched, normalised to no trailing "/".

    Returns None when there is no allowlist (the loopback default has no entry
    to echo) or nothing matched. The normalisation mirrors ``_origin_allowed``
    exactly, so an origin the policy allowed always yields its matched entry
    here (#76).
    """
    if not allowed_origins:
        return None
    normalised = origin_policy.normalise_origin(origin)
    for entry in allowed_origins:
        candidate = origin_policy.normalise_origin(entry)
        if normalised == candidate:
            return candidate
    return None


def _host_authority(host: str) -> str:
    """``host`` in the spelling an authority uses: an IPv6 literal in brackets.

    A URL authority and a ``Host`` header both write an IPv6 literal as
    ``[::1]``, and neither accepts the bare form: pydantic reads
    ``http://::1:8090`` as an empty host, and the SDK's matcher never matches
    ``::1`` against ``Host: [::1]``. One place decides the spelling, so the
    auth URLs, the Host allowlist and the startup message cannot disagree
    (issue #134).

    Idempotent: an already-bracketed value is returned unchanged, so a
    literal that came from a config file in that spelling is not bracketed
    twice. IPv4 literals and host names carry no colon and are returned
    unchanged.
    """
    if ":" in host and not host.startswith("["):
        return f"[{host}]"
    return host


def _allowed_host_patterns(
    host: str,
    allowed_origins: list[str] | None,
    allowed_hosts: list[str] | None = None,
    interface_hosts: list[str] | None = None,
) -> list[str]:
    """Host-header patterns paired with :func:`_allowed_origin_patterns`.

    The Host header names the address the client connected to, so with the
    loopback default it must be loopback *plus the bind host*. A wildcard
    bind (``0.0.0.0``/``::``) has no Host form of its own: it takes the
    host's own interface addresses, or an explicit ``allowed_hosts`` list,
    which replaces the derived set (issue #59 — loopback-only on a wildcard
    bind 421'd every LAN/tailnet client while the custom routes stayed open).
    An explicit origin allowlist means the operator fronts the server with a
    real hostname, so that hostname's hosts are allowed alongside loopback.
    """
    patterns = origin_policy.loopback_host_patterns()
    bind = (host or "").strip()
    if _is_wildcard_bind(bind):
        # 0.0.0.0 / :: : clients address this host's real interfaces. An
        # explicit list is the operator's word and replaces the derived set;
        # an empty one reads as "derive" (the allowed_origins precedent).
        if allowed_hosts:
            patterns.extend(allowed_hosts)
        else:
            # build_app enumerates once and passes the result in, so the
            # warning it logs cannot disagree with the enforced list.
            for address in (
                interface_hosts if interface_hosts is not None else _interface_host_candidates()
            ):
                if ":" in address:
                    patterns.append(f"[{address}]")
                    patterns.append(f"[{address}]:*")
                else:
                    patterns.append(address)
                    patterns.append(f"{address}:*")
    elif bind and _host_authority(bind) not in origin_policy.LOOPBACK_AUTHORITIES:
        # Non-wildcard bind (a LAN address, or an IPv6 literal): clients
        # address it directly. Bracketed, because a Host header and a URL
        # authority both spell an IPv6 literal that way (issue #134). A bind
        # whose authority is already in the shared loopback set needs nothing
        # appended: the seed carries the bracketed forms, and adding the bare
        # spellings would put entries in the list that no Host header matches.
        authority = _host_authority(bind)
        patterns.append(authority)
        patterns.append(f"{authority}:*")
    if allowed_hosts and not _is_wildcard_bind(bind):
        # A specific bind already allows its own address; explicit entries
        # add the names a proxy or published address presents.
        patterns.extend(allowed_hosts)
    if allowed_origins:
        for origin in allowed_origins:
            try:
                hostname = urllib.parse.urlparse(origin).hostname
            except ValueError:
                continue
            if hostname:
                patterns.append(hostname)
                patterns.append(f"{hostname}:*")
    # dict.fromkeys: de-duplicate while keeping a deterministic order.
    return list(dict.fromkeys(patterns))


def _security_settings(
    host: str,
    allowed_origins: list[str] | None,
    allowed_hosts: list[str] | None = None,
    interface_hosts: list[str] | None = None,
) -> TransportSecuritySettings:
    """Build the DNS-rebinding settings from the existing origin policy."""
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_origins=_allowed_origin_patterns(allowed_origins),
        allowed_hosts=_allowed_host_patterns(
            host, allowed_origins, allowed_hosts, interface_hosts
        ),
    )


class _HmacTokenVerifier:
    """``TokenVerifier`` protocol for a single shared Bearer secret.

    The SDK's OAuth-shaped ``AuthSettings`` is not what this server has: the
    protocol is one method, and ``verify_token`` compares the presented Bearer
    token against the single shared secret through
    :func:`guaipeca.token_compare.compare_token`. There is no issuer, no
    audience and no scope list to consult.
    """

    def __init__(self, expected_token: str) -> None:
        self._expected_token = expected_token
        # Encode once here rather than per request. The auth-token environment
        # variable is read from the environment, and Python decodes env vars
        # with ``surrogateescape``, so a value set under a non-UTF-8 locale can
        # contain lone surrogates that ``encode("utf-8")`` refuses -- encoding
        # lazily in the request path would turn that into a 500 on every
        # authenticated route, the exact failure mode this module exists to
        # prevent. A secret that cannot be encoded can never match a token on
        # the wire, so record ``None`` and fail closed.
        self._expected_bytes: bytes | None = encode_secret(expected_token)

    async def verify_token(self, token: str) -> AccessToken | None:
        if self._expected_bytes is None:
            return None
        # ``hmac.compare_digest`` only accepts ASCII *str*; a non-ASCII token
        # (e.g. a UTF-8 Bearer secret sent on the wire) would raise
        # ``TypeError`` and surface as a 500. Compare bytes instead: the
        # compare stays constant-time, and a bad token now fails closed
        # with ``None`` instead of crashing. Never swap this for ``==``.
        #
        # The token arrives latin-1-decoded (starlette decodes raw header
        # bytes with ``decode("latin-1")``), so encode it back with latin-1
        # to recover the wire bytes; encoding it as UTF-8 would double-encode
        # and reject a legitimately configured non-ASCII secret.
        # ``surrogateescape`` keeps a token that cannot round-trip through
        # latin-1 from raising -- it simply fails to match.
        if not compare_token(
            token, self._expected_bytes, presented_encoding=HEADER_ENCODING
        ):
            return None
        return AccessToken(token=token, client_id="guaipeca", scopes=[])


# ---- Non-MCP route handlers -------------------------------------------------


def _unauthorized() -> JSONResponse:
    """Body the hand-rolled server sent from ``_send_json(401, {...})``."""
    return JSONResponse({"error": "unauthorized"}, status_code=401)


def _check_bearer(request: Any, auth_token: str | None) -> bool:
    """Bearer check for the non-MCP routes (``/health``, ``/tools``, ...).

    The SDK guards ``/mcp`` itself through the token verifier; these routes
    bypass that wrapper, so they run the same comparison through
    :func:`guaipeca.token_compare.compare_token`.
    """
    if not auth_token:
        return True
    header = request.headers.get("authorization", "")
    if not header.startswith("Bearer "):
        return False
    # ``hmac.compare_digest`` rejects non-ASCII *str* with ``TypeError`` (a
    # malformed/foreign Bearer token used to turn a 401 into a 500 here).
    # Compare bytes so the compare is still constant-time while a non-ASCII
    # token fails closed with ``False``. Do not swap for ``==``.
    #
    # starlette decoded the header as latin-1, so encode the presented value
    # back with latin-1 to recover the exact wire bytes (starlette's decode is
    # lossless, so this round-trips). The secret side is UTF-8: that is what a
    # client sends on the wire. Encoding the header with UTF-8 here would
    # double-encode and reject a correct non-ASCII secret.
    #
    # The secret is encoded per call rather than cached because this is a plain
    # function with no constructor. The environment variable it comes from is
    # decoded by Python with ``surrogateescape``, so a value set under a
    # non-UTF-8 locale can hold lone surrogates that ``encode`` refuses; fail
    # closed (False) instead of raising a 500 on every route.
    expected = encode_secret(auth_token)
    # ``surrogateescape`` here rescues lone surrogates only - the ones a token
    # set under a non-UTF-8 locale can carry. It does NOT make an arbitrary
    # non-latin-1 character safe: "don\u2019t".encode("latin-1",
    # "surrogateescape") raises. In practice the presented side never exceeds
    # U+00FF, because Starlette decodes header bytes as latin-1, so this cannot
    # raise from a real request - but the protection is the decode, not this
    # error handler.
    #
    # Residual, documented rather than "fixed" (#43): ``compare_digest`` returns
    # early when the lengths differ, so timing could in principle distinguish a
    # wrong-length token from a wrong-value one. Measured here at ~25ns
    # (0.110us equal-length vs 0.084us empty, ~1/400,000th of a LAN RTT), masked
    # by network jitter.
    #
    # Hashing both sides to a fixed 32 bytes WOULD close that gate - two SHA-256
    # digests are always the same length, so the early return never fires. It
    # costs one digest per request. Deliberately not done here: the measured
    # magnitude does not justify it, and this should fold into a change that
    # rewrites the comparison wholesale rather than sitting alone.
    #
    # That comparison now lives in token_compare.compare_token, and the residual
    # stays open there.
    return compare_token(header[7:], expected, presented_encoding=HEADER_ENCODING)


# #73/#75: the methods each route actually serves, keyed by the path a request
# arrives with. The preflight must advertise only these (#73), and a path that
# is not in this table is unknown to the app, so its preflight must not claim
# a 204 the real request would 404 (#75). One table feeds both so the two
# checks cannot disagree.
#
# Derived from the route table in build_app() and the SDK's own routes: /mcp is
# the SDK's Streamable HTTP route (POST, plus GET/DELETE for session teardown),
# /mcp/ is the explicit redirect route, /sse is the legacy SSE stream (GET),
# /messages is the SSE message Mount (POST), and /download/... and /messages/...
# are prefix matches because the download filename keeps embedded slashes
# (``:path`` converter) and the Mount answers under its trailing-slash prefix.
_ROUTE_METHODS: dict[str, str] = {
    "/health": "GET, OPTIONS",
    "/tools": "GET, OPTIONS",
    "/documents": "DELETE, OPTIONS",
    "/mcp": "POST, GET, DELETE, OPTIONS",
    "/mcp/": "POST, GET, DELETE, OPTIONS",
    "/sse": "GET, OPTIONS",
    "/messages": "POST, OPTIONS",
}


def _allowed_methods_for_path(path: str) -> str | None:
    """The methods the app serves at ``path``, or None for an unknown path.

    See :data:`_ROUTE_METHODS` for the source of the table. ``/download/`` and
    ``/messages/`` are prefix matches: the download filename keeps embedded
    slashes and the SSE message Mount answers under its trailing-slash prefix.
    """
    if path.startswith("/download/"):
        return "GET, OPTIONS"
    if path.startswith("/messages/"):
        return "POST, OPTIONS"
    return _ROUTE_METHODS.get(path)


# The three paths whose endpoint runs the SDK's own Origin gate: the
# streamable HTTP route, and the legacy SSE transport's two routes (both call
# ``TransportSecurityMiddleware.validate_request``). One literal per route,
# shared by the route build below and by the set ``_CorsMiddleware``
# canonicalises an Origin for, so the guarded path and the real route cannot
# diverge (#300). ``_ROUTE_METHODS`` spells the same paths for the preflight
# table, which is a different question.
_STREAMABLE_HTTP_PATH = "/mcp"
_SSE_PATH = "/sse"
_SSE_MESSAGE_PATH = "/messages/"
_GATE_B_PATHS: tuple[str, ...] = (
    _STREAMABLE_HTTP_PATH,
    _SSE_PATH,
    _SSE_MESSAGE_PATH,
)


class _CorsMiddleware:
    """Add ``Access-Control-Allow-Origin`` and answer CORS preflights.

    The SDK validates the Origin header (DNS-rebinding protection) but does not
    emit CORS response headers, so without this a browser client passes the
    origin check and then has its response withheld.

    Origin policy: a non-empty Origin that fails ``_origin_allowed`` is answered
    with 403 here, before any route runs. A request with no Origin gets ``*``
    when no auth token is configured and ``null`` when one is; a validated
    Origin is echoed back - with an allowlist, the entry that matched
    (normalised, no trailing "/"), not the raw request text (issue #76).

    A lone empty ``Origin`` header is filtered as absent: it carries no origin
    to match, so the no-Origin policy above applies (issue #79). An Origin
    containing control bytes or longer than 2048 bytes is answered 400 before
    matching or echoing (issue #77, see ``_origin_is_well_formed``).

    Every ``Origin`` header must match: a request carrying two, one allowed and
    one not, is rejected (issue #39). Browsers send at most one, but a proxy or
    a hand-built request can send several, and the control is all-must-match.

    Preflights are answered here with ``204`` (issue #36). The routes never
    handle ``OPTIONS``: without this they answered ``405`` carrying an ACAO
    header, which reads like working CORS while the browser still aborts. The
    advertised methods are the ones the path actually serves (issue #73, see
    ``_allowed_methods_for_path``), and a preflight for a path the app does not
    serve is delegated to the inner app so it gets the same 404 the real
    request would (issue #75).

    ``guarded_paths`` are the paths whose endpoint runs the SDK's own Origin
    gate. On those paths, and only when no allowlist is configured, the value
    the inner app sees is the canonical spelling of a loopback Origin
    (``origin_policy.canonicalise_origin``): the SDK compares literals, so a
    loopback address the pattern list does not enumerate is refused there
    although this middleware accepted it (#300). The rewrite happens after
    this middleware's own decision and after ``allow`` is computed, so the
    decision is still taken on the client's bytes and the echo is still the
    client's value. The default is empty: a middleware built without it
    behaves exactly as before.
    """

    def __init__(
        self,
        app: Any,
        auth_token: str | None,
        allowed_origins: list[str] | None,
        guarded_paths: tuple[str, ...] = (),
    ) -> None:
        self.app = app
        self.auth_token = auth_token
        self.allowed_origins = allowed_origins
        self.guarded_paths = guarded_paths

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # #39: read EVERY Origin header. Reading only the first made the check
        # first-must-match; the policy is all-must-match, and a disallowed
        # second header used to be invisible.
        origins = [
            value.decode("latin-1").strip()
            for key, value in scope.get("headers", [])
            if key == b"origin"
        ]
        origins = [value for value in origins if value]

        for candidate in origins:
            # #77: reject origins no browser could have produced BEFORE
            # matching or echoing (see _origin_is_well_formed). The check
            # lives in this same loop so the all-must-match pass covers
            # every Origin header in one pass.
            if not _origin_is_well_formed(candidate):
                response = JSONResponse({"error": "invalid origin"}, status_code=400)
                await response(scope, receive, send)
                return
            if not _origin_allowed(candidate, self.allowed_origins):
                # The SDK's transport security would reject this too; answering
                # here keeps the 403 and stops a disallowed origin reaching any
                # route.
                response = JSONResponse({"error": "origin not allowed"}, status_code=403)
                await response(scope, receive, send)
                return

        origin = origins[0] if origins else ""
        # #76: with an allowlist, echo the entry that matched (normalised,
        # no trailing "/"), not the raw request origin - otherwise a trailing
        # "/" in the request would survive into ACAO. Without an allowlist
        # there is no entry to echo, so the request origin is echoed as
        # before; an absent origin keeps the "*" / "null" rule.
        if origin:
            matched = _matched_origin(origin, self.allowed_origins)
            allow = matched if matched is not None else origin
        else:
            allow = "*" if not self.auth_token else "null"

        # #300: the SDK's gate reads the Origin again from the scope and
        # compares literals, so on the paths it guards the inner app is handed
        # the canonical spelling. Deliberately below the all-must-match loop
        # and below ``allow``: everything above decided on the raw value, and
        # the echo must stay the client's value or a browser drops the
        # response. Skipped under an allowlist -- gate B is built from the same
        # entries, and an exact compare is what keeps the two legs agreeing.
        if (
            self.guarded_paths
            and not self.allowed_origins
            and origins
            and scope["path"] in self.guarded_paths
        ):
            scope = {
                **scope,
                "headers": [
                    (
                        key,
                        origin_policy.canonicalise_origin(
                            value.decode("latin-1")
                        ).encode("latin-1"),
                    )
                    if key == b"origin"
                    else (key, value)
                    for key, value in scope.get("headers", [])
                ],
            }

        async def send_with_cors(message: Any) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.append((b"access-control-allow-origin", allow.encode("latin-1")))
                if origin:
                    # #78: combine with a Vary the inner app already sent
                    # instead of appending a second header: the browser treats
                    # them as one union, but two headers where one suffices is
                    # a bug, and the inner app's value must not be dropped.
                    existing = [
                        part.strip()
                        for key, value in headers
                        if key == b"vary"
                        for part in value.decode("latin-1").split(",")
                    ]
                    # "*" already means "vary on everything" — don't append Origin.
                    if "*" not in existing and not any(part.lower() == "origin" for part in existing):
                        existing.append("Origin")
                    headers = [(key, value) for key, value in headers if key != b"vary"]
                    headers.append((b"vary", ", ".join(existing).encode("latin-1")))
                message = {**message, "headers": headers}
            await send(message)

        if scope["method"] == "OPTIONS":
            # #36: answer the preflight. Every Origin has already been vetted
            # above, so this request is from an allowed (or absent) origin.
            # #75: a path the app does not serve must not get a blanket 204 -
            # delegate to the inner app so the preflight gets the same 404
            # the real request would.
            methods = _allowed_methods_for_path(scope["path"])
            if methods is None:
                await self.app(scope, receive, send_with_cors)
                return
            # #73: advertise only the methods the path actually serves; the
            # old hardcoded list invited requests that would 405.
            response = Response(
                status_code=204,
                headers={
                    "access-control-allow-origin": allow,
                    "access-control-allow-methods": methods,
                    "access-control-allow-headers": (
                        "Authorization, Content-Type, Mcp-Session-Id"
                    ),
                    "access-control-max-age": "600",
                    **({"vary": "Origin"} if origin else {}),
                },
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send_with_cors)


class _HostMiddleware:
    """Answer 421 for a Host header the allowlist rejects, on every route.

    The SDK applies its DNS-rebinding check only on the routes it builds
    itself; the custom routes (``/health``, ``/tools``, ``/download``,
    ``DELETE /documents``, the ``/mcp/`` redirect) would otherwise answer any
    Host header (issue #59). This wraps the whole app once and reads the Host
    exactly the way the SDK does (``Headers(scope).get("host")`` — the first
    header, a missing one is a rejection), so every route gets its verdict
    from the SDK's own matcher: there is no second implementation to drift
    from.

    Host only: the Origin arm stays in :class:`_CorsMiddleware` (403). A
    rejected Host is answered before auth and before origin — the order
    ``validate_request`` uses on ``/mcp`` — with a body byte-identical to the
    SDK's, so a client cannot tell which layer answered.
    """

    def __init__(self, app: Any, security: TransportSecuritySettings) -> None:
        self.app = app
        self.security = security
        # A fresh app starts with a fresh warning window instead of inheriting
        # throttle state from an earlier app built in the same process.
        _TRANSPORT_LOG_FILTER.reset()
        # The matcher is a private SDK method. Check before binding, the
        # _lowlevel_server pattern: an SDK rename must fail loudly at build
        # time, not silently reopen the custom routes.
        middleware = TransportSecurityMiddleware(security)
        if not hasattr(middleware, "_validate_host"):
            raise RuntimeError(
                "TransportSecurityMiddleware no longer has '_validate_host', so "
                "the SDK's matcher has been renamed or removed. Guaipeca's Host "
                "allowlist would stop applying to the custom routes rather than "
                "fail. Update _HostMiddleware() to use the SDK's new hook (see "
                "issue #59); do not drop this check."
            )
        # Bound once at build time: the settings are fixed for the app's life.
        self._validate_host = middleware._validate_host

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        # Keyword, not positional: the first constructor argument is a
        # str->str mapping, and the scope is a third thing (see the SDK's
        # own RequestBodyLimitMiddleware usage).
        host = Headers(scope=scope).get("host")
        if not self._validate_host(host):
            # Byte-identical to the SDK's 421 on /mcp.
            await Response("Invalid Host header", status_code=421)(scope, receive, send)
            return
        await self.app(scope, receive, send)


def _server_config(config: GuaipecaConfig) -> Any:
    """``config.server`` if present, else None.

    No validation happens here: a duck-typed test config with a partial
    ``server`` section is returned as-is, and each caller applies its own
    default for a missing attribute (``auth_token``, ``max_body_size``, ...).
    An object without a ``server`` section means "no server settings", so the
    documented defaults apply.
    """
    return getattr(config, "server", None)


def _build_sse_app(
    lowlevel_server: Any,
    *,
    max_body_size: int,
    transport_security: TransportSecuritySettings,
) -> Any:
    """Build the legacy SSE Starlette app around an existing low-level server.

    ``MCPServer.sse_app()`` is the SDK's ready-made transport: on ``GET /sse``
    it opens an SSE stream and emits an ``endpoint`` event pointing at
    ``POST /messages?session_id=...``. It drives whatever server sits on
    ``_lowlevel_server``, and the SDK exposes no public way to swap that — so
    the assignment below is deliberate and is the only way to keep our
    existing tool registry (:func:`guaipeca.mcp_sdk.tools.build_server`).
    ``tests/test_mcp_sdk_tools.py::test_mcpserver_still_exposes_lowlevel_attribute``
    guards the private attribute so an SDK upgrade fails loudly instead of
    silently losing ``/sse``.

    ``message_path`` is ``/messages/`` *with* the trailing slash: the SDK routes
    it as a Starlette ``Mount``, so ``/messages`` answers with a 307 and most
    SSE clients drop the request body rather than follow a redirect on POST.
    See :func:`_build_sse_app`'s inline comment and
    ``test_sse_endpoint_does_not_redirect_post``.

    The returned app carries no Bearer check of its own; ``build_app`` passes it
    through :func:`_guard_asgi` before merging its routes.
    """
    from mcp.server.mcpserver.server import MCPServer

    wrapper = MCPServer("guaipeca")
    # Intentional: reuse the Server built by build_server(), with Guaipeca's
    # tools, instead of a fresh one with only the SDK's defaults.
    #
    # Check BEFORE assigning. ``MCPServer.__init__`` sets this attribute itself,
    # and the class has no ``__slots__``, so on a release that renamed it our
    # assignment would silently create a new unused attribute: ``sse_app()``
    # would drive the SDK's own default server and /sse would serve ZERO tools,
    # with no error at startup or at request time. Testing for the attribute's
    # existence up front catches a rename whether or not assignment succeeds.
    if not hasattr(wrapper, "_lowlevel_server"):
        raise RuntimeError(
            "MCPServer no longer sets '_lowlevel_server' in __init__, so the "
            "SDK's private hook has been renamed or removed. Guaipeca's SSE "
            "transport would serve an empty tool list rather than fail. Update "
            "_build_sse_app() to use the SDK's new hook (see issue #25); do not "
            "drop this check."
        )
    wrapper._lowlevel_server = lowlevel_server
    # transport_security is always passed, so sse_app()'s host fallback (used
    # only when it is None) never fires: one settings object per build_app,
    # shared with the streamable app and the outer Host middleware.
    return wrapper.sse_app(
        sse_path=_SSE_PATH,
        # "/messages/" with the trailing slash, deliberately. The SDK routes this
        # as a Mount, so the canonical path is "/messages/"; advertising
        # "/messages" makes Starlette's redirect_slashes answer a legacy
        # client's POST with a 307, which most SSE clients do not follow for a
        # POST (the request body is dropped and the session never reaches the
        # transport). The old hand-rolled server accepted both.
        message_path=_SSE_MESSAGE_PATH,
        max_request_body_size=max_body_size,
        transport_security=transport_security,
    )


def _guard_asgi(
    endpoint: Any, auth_token: str | None, *, deprecation_headers: bool = False
) -> Any:
    """Require our Bearer token in front of a single ASGI callable.

    ``sse_app()`` is built by the SDK outside ``build_app``'s auth
    configuration (that only covers ``/mcp``), so without this ``/sse`` and
    ``/messages`` would be the one unauthenticated way in when a token is set.
    A request without a valid token is answered with our usual 401 body before
    the SSE transport sees it. No token configured means no wrapper, matching
    the other custom routes.

    ``deprecation_headers`` marks the response as deprecated and points at the
    preferred endpoint (RFC 8594 ``Deprecation`` + RFC 8288 ``Link``). A legacy
    SSE client never reads the MCP ``initialize`` instructions, so this response
    is the only place it can be told. Headers are added when the SSE stream
    starts, not on every POST, because that is where a client decides to keep
    the connection.
    """

    async def _send_deprecated(send: Any) -> Any:
        async def _wrapped(message: Any) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                if not any(k.lower() == b"deprecation" for k, _ in headers):
                    headers.append((b"deprecation", b"true"))
                    headers.append((b"link", b'</mcp>; rel="alternate"; type="application/json"'))
                    message = {**message, "headers": headers}
            await send(message)

        return _wrapped

    if not auth_token:
        if not deprecation_headers:
            return endpoint

        async def _plain(scope: Any, receive: Any, send: Any) -> None:
            await endpoint(scope, receive, await _send_deprecated(send))

        return _plain

    async def _guarded(scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await endpoint(scope, receive, send)
            return
        request = Request(scope, receive)
        if not _check_bearer(request, auth_token):
            await _unauthorized()(scope, receive, send)
            return
        if deprecation_headers:
            send = await _send_deprecated(send)
        await endpoint(scope, receive, send)

    return _guarded


def _health(server_instance: GuaipecaMCPServer):
    async def _handler(request: Any) -> JSONResponse:
        # The Bearer check is applied by _guard_asgi in build_app; the token
        # is read there, once, so the handler never recomputes it.
        return JSONResponse({"status": "ok", "server": "guaipeca", "version": __version__})

    return _handler


def _tools(server_instance: GuaipecaMCPServer):
    async def _handler(request: Any) -> JSONResponse:
        # Same list the SDK advertises: _tools_with_corpus_enum() is what
        # build_server()'s tools/list handler returns.
        return JSONResponse(
            {
                "tools": server_instance._tools_with_corpus_enum(),
                # Transport facts for a human or a client that probes here
                # before connecting. The same preference is also in the MCP
                # initialize `instructions` for clients that never read this.
                "transports": {
                    "preferred": "streamable-http",
                    "endpoints": {
                        "streamable-http": "/mcp",
                        "sse": "/sse",
                    },
                    "note": (
                        "Use POST /mcp. It serves both protocol eras on one "
                        "endpoint. The legacy SSE transport is served for "
                        "compatibility and is deprecated upstream."
                    ),
                },
            }
        )

    return _handler


def _download(server_instance: GuaipecaMCPServer):
    """``GET /download/{corpus}/{filename}`` with the same checks and errors."""

    async def _handler(request: Any) -> Any:
        # The Bearer check is applied by _guard_asgi in build_app (task 2.2).
        # Starlette decodes the path; ``:path`` keeps embedded slashes so the
        # traversal checks below see the same string the old handler did.
        corpus_name = request.path_params["corpus"]
        filename = request.path_params["filename"]

        if ".." in filename or filename.startswith("/"):
            return JSONResponse({"error": "invalid filename"}, status_code=400)
        if ".." in corpus_name or corpus_name.startswith("/"):
            return JSONResponse({"error": "invalid corpus"}, status_code=400)

        corpus_cfg = server_instance.config.get_corpus(corpus_name)
        if corpus_cfg is None:
            return JSONResponse({"error": f"corpus not found: {corpus_name}"}, status_code=404)

        corpus_path = Path(corpus_cfg.path)
        file_path = corpus_path / filename
        try:
            resolved_path = file_path.resolve()
            relative_path = resolved_path.relative_to(corpus_path.resolve())
        except ValueError:
            return JSONResponse({"error": "path outside corpus directory"}, status_code=400)

        if not file_path.exists() or not file_path.is_file():
            return JSONResponse({"error": f"file not found: {filename}"}, status_code=404)

        # Reject reserved and hidden names using the same predicates the
        # upload and scanner paths apply (uploads._is_reserved_name and the
        # dotfile rule at uploads._iter_manageable_documents), on every
        # resolved component so nested dot-directories are covered too.
        if any(
            part.startswith(".") or _is_reserved_name(part)
            for part in relative_path.parts
        ):
            return JSONResponse(
                {"error": f"file not found: {relative_path}"},
                status_code=404,
            )

        # Serve only documents the corpus index tracks. Run the generation
        # refresh and the membership check off the event loop: both touch disk
        # and take the corpus's reload lock. Fail closed when the searcher is
        # unavailable or cannot adopt a generation.
        def _is_tracked_after_refresh() -> bool:
            searcher = getattr(server_instance, "searcher", None)
            refresh = getattr(searcher, "refresh_if_changed", None)
            if refresh is not None:
                try:
                    refresh()
                except Exception as e:  # pragma: no cover - never fail a request
                    logger.warning("index refresh check failed: %s", e)
            corpus_idx = getattr(searcher, "corpora", {}).get(corpus_name)
            if corpus_idx is None:
                return False
            return bool(corpus_idx.is_tracked_file(resolved_path))

        try:
            tracked = await asyncio.to_thread(_is_tracked_after_refresh)
        except layout.GenerationUnstable:
            # A rebuild is in progress and no consistent generation is
            # available yet; a request must not fail because of that
            # (CorpusIndex.refresh_if_changed: "a request must not fail
            # because a rebuild is in progress"). Map to this route's
            # not-found shape rather than a 500.
            tracked = False

        if not tracked:
            return JSONResponse(
                {"error": f"file not found: {relative_path}"},
                status_code=404,
            )

        content_type, _ = mimetypes.guess_type(str(file_path))
        return FileResponse(
            file_path,
            media_type=content_type or "application/octet-stream",
            filename=filename,
        )

    return _handler


def _delete_documents(server_instance: GuaipecaMCPServer):
    """``DELETE /documents?corpus=&filename=`` — delegates to ``_handle_delete``."""

    async def _handler(request: Any) -> JSONResponse:
        # The Bearer check is applied by _guard_asgi in build_app (task 2.2).
        corpus_name = request.query_params.get("corpus")
        filename = request.query_params.get("filename")
        if not corpus_name or not filename:
            return JSONResponse({"error": "corpus and filename required"}, status_code=400)

        # delete_upload() does file I/O; keep it off the event loop. The
        # reindex is refused, not performed (Q1/R2, F6): the CLI is the only
        # builder, so ``do_index`` is False and the same ``index_refused``
        # information the ``delete`` MCP tool returns is surfaced here.
        result = await asyncio.to_thread(
            server_instance._handle_delete, corpus_name, filename, False
        )
        if not result.get("error"):
            result["indexed"] = False
            result["index_refused"] = server_instance._refuse_in_process_index(
                "delete"
            )["error"]
        status = 400 if result.get("error") else 200
        return JSONResponse(_sanitise_write_result(result), status_code=status)

    return _handler


def _mcp_trailing_slash(request: Any) -> RedirectResponse:
    """``/mcp/`` -> ``/mcp`` (308, method-preserving)."""
    return RedirectResponse("/mcp", status_code=308)


# Set once the unauthenticated-loopback warning has been emitted, so the two
# call sites (cmd_serve and build_app) do not each print it.
_BIND_ANNOUNCED = False


def _check_bind_exposure(bind_host: str, auth_token: str | None) -> None:
    """Refuse to start a public bind that has no authentication.

    A bind address that is not loopback-only makes every route reachable by any
    client that can route to this host: ``/download`` serves stored documents
    and the ``upload``/``delete`` tools write and remove files. A log warning
    is not a control on a machine reachable from more than one network, so the
    combination is refused outright rather than advised against.

    There is deliberately no override flag. An operator who wants the service
    reachable sets an ``auth_token``; one who does not want auth keeps the bind
    on loopback and reaches it through a tunnel.

    A loopback bind with no token is a legitimate configuration (it is the
    default, and the sensible one on a single-user host), so it is allowed — but
    it is announced, because "this port needs no credentials" is something the
    operator should know rather than infer.

    Raises:
        ValueError: when ``bind_host`` is not loopback-only and no
            ``auth_token`` is configured.
    """
    _check_bind_exposure_and_announce(bind_host, auth_token, announce=True)


def _check_bind_exposure_and_announce(
    bind_host: str,
    auth_token: str | None,
    *,
    announce: bool,
    section: str = "server",
    env_var: str = "GUAIPECA_AUTH_TOKEN",
) -> None:
    """Body of :func:`_check_bind_exposure`, with announcement made optional.

    ``cmd_serve`` runs the check before constructing the server (so a refusal
    does not pay for the embedding model), and ``build_app`` runs it again as the
    last line of defence for callers that build the app directly. The
    *announcement* must happen once per process, so only the first caller asks
    for it; the refusal is raised by whichever runs.

    *section* and *env_var* name the config fields and environment variable in
    the refusal. The defaults reproduce ``server.host`` / ``server.auth_token`` /
    ``GUAIPECA_AUTH_TOKEN`` byte-for-byte; the browser UI passes ``ui`` and
    ``GUAIPECA_UI_AUTH_TOKEN``.
    """
    if auth_token:
        return
    if not _is_non_loopback_host(bind_host):
        if announce:
            globals()["_BIND_ANNOUNCED"] = True
            _announce_unauthenticated_loopback(bind_host)
        return
    if section == "server":
        exposure = (
            "Every route would be reachable without authentication, including "
            "/download and the upload/delete tools.\n"
        )
    else:
        exposure = (
            "Every page would be reachable without authentication, including "
            "indexed documents and search results.\n"
        )
    raise ValueError(
        f"refusing to serve an unauthenticated public bind: {section}.host={bind_host!r} "
        f"is not loopback-only and no {section}.auth_token is configured.\n"
        f"{exposure}"
        f"Set {env_var} in the service environment (recommended - "
        "it keeps the secret out of the config file), or set "
        f"{section}.auth_token "
        "in the config, to require auth. Or set "
        f"{section}.host to 127.0.0.1 to "
        "serve this machine only."
    )


def _announce_unauthenticated_loopback(bind_host: str) -> None:
    """Announce that a loopback bind is serving without authentication.

    Not a refusal: loopback-only with no token is the default and is fine on a
    single-user host. It is stated on every start rather than once, and there is
    no way to silence it — the day someone widens the bind is the day this line
    stops being true, and a suppressed warning would not be there to say so.

    Emitted through the logger only. ``cli.main`` installs a stream handler, so
    the record already reaches stderr (where the operator and journald see it)
    with the timestamp and level; adding a second ``print`` would say it twice.
    """
    message = (
        f"serving without authentication on {bind_host!r} (loopback only): "
        "every route is open to anything running on this machine, including "
        "/download and the upload/delete tools. Set GUAIPECA_AUTH_TOKEN to require "
        "a Bearer token."
    )
    logger.warning(message)


def build_app(
    config: GuaipecaConfig,
    server_instance: GuaipecaMCPServer,
    *,
    host: str | None = None,
    port: int | None = None,
) -> Any:
    """Assemble the HTTP app: SDK Streamable HTTP plus Guaipeca's plain endpoints.

    Returns the SDK app wrapped in :class:`_CorsMiddleware` and
    :class:`_HostMiddleware` (ASGI callables), so the annotation is ``Any``
    rather than ``Starlette``.

    ``host`` is the bind address, used to refuse an unauthenticated public
    bind and to add its Host header form to the allowlist. Omitted, the
    loopback defaults apply.

    ``port`` is the port the server actually bound, advertised in the auth
    issuer/resource URLs. Omitted, ``server.port`` is used — which is the
    wrong value whenever ``serve``'s port probe fell back.

    Raises:
        ValueError: when ``host`` binds beyond loopback and no ``auth_token``
            is configured. See :func:`_check_bind_exposure`. Also when the
            resolved bind host is not a string, naming ``server.host``: a
            config that bypassed the loader (``from_yaml(validate_types=False)``
            or direct construction) must not reach the helpers as ``None``.
            Also when the resolved bind host carries an IPv6 zone id (#227).
    """
    server_config = _server_config(config)
    auth_token = getattr(server_config, "auth_token", None)
    max_body_size = getattr(server_config, "max_body_size", DEFAULT_MAX_BODY_SIZE)
    allowed_origins = getattr(server_config, "allowed_origins", None)
    # Refuse an unmatchable entry (a scheme, a stray '*') before anything is
    # built, so serve() turns it into the same Error:-line exit as the origin
    # list (issue #59).
    allowed_hosts = _validate_allowed_hosts(getattr(server_config, "allowed_hosts", None))
    bind_host = host or getattr(server_config, "host", "127.0.0.1")
    # The loader rejects a non-string server.host (config.type_errors()), but a
    # direct caller or from_yaml(validate_types=False) bypasses it. Refuse here,
    # before the value reaches _check_bind_exposure_and_announce (which would
    # misreport None as an unauthenticated public bind) or _is_wildcard_bind.
    # The resolved value, so an explicit host= override is still honoured.
    if not isinstance(bind_host, str):
        # Name the source that actually supplied the bad value: the caller's
        # explicit host= argument, or the config field. The config is not at
        # fault when the caller passed a non-string host=.
        from_arg = host is not None and bind_host is host
        if from_arg:
            raise ValueError(
                f"host= must be a string, got: {type(bind_host).__name__}. "
                f"Pass a string host=, or omit it to use server.host."
            )
        raise ValueError(
            f"server.host must be a string, got: {type(bind_host).__name__}. "
            f"Set server.host to a string in the config."
        )
    if "%" in bind_host:
        from_arg = host is not None and bind_host is host
        if from_arg:
            raise ValueError(
                _zone_scoped_host_error(
                    bind_host,
                    "host= (overriding server.host)",
                    allowed_hosts_key="server.allowed_hosts",
                )
            )
        raise ValueError(_zone_scoped_host_error(bind_host))

    # Announce only if nobody has yet: cmd_serve checks before constructing the
    # server, so in the normal serve path the warning has already been emitted
    # and this call is the enforcement backstop. Direct build_app() callers
    # (tests, embedders) still get the announcement.
    _check_bind_exposure_and_announce(
        bind_host, auth_token, announce=not _BIND_ANNOUNCED
    )
    globals()["_BIND_ANNOUNCED"] = True

    # One settings object feeds the streamable app, the SSE app and (from
    # here on) the outer Host middleware: /mcp, /sse, /messages and every
    # custom route see the same allowlist (issue #59). Enumerate the
    # interfaces once, so the enforced list and the warning cannot disagree.
    wildcard_default = _is_wildcard_bind(bind_host) and not allowed_hosts
    interface_hosts = _interface_host_candidates() if wildcard_default else None
    security = _security_settings(
        bind_host, allowed_origins, allowed_hosts, interface_hosts
    )
    # The effective allowlist, once per build_app: it is what every route
    # matches a client's Host header against (issue #59).
    logger.info(
        "Host allowlist for DNS-rebinding protection: %s",
        ", ".join(security.allowed_hosts),
    )
    if wildcard_default:
        # The derived set is best effort and sees only this process's view of
        # the machine: a published/NAT address or a proxy hostname is invisible
        # here (a bridge-mode container sees only its internal addresses).
        # Name what was derived and the escape hatch; never refuse to start —
        # the documented container shape publishes on 127.0.0.1 while binding
        # 0.0.0.0 inside.
        derived = ", ".join(f"[{a}]" if ":" in a else a for a in (interface_hosts or []))
        if _derived_loopback_only(interface_hosts or []):
            logger.warning(
                "wildcard bind %r: Host allowlist derived only loopback "
                "addresses (%s). A Host that is not in the allowlist gets 421 "
                "Invalid Host header — with this derivation that is every "
                "client on the network unless server.allowed_origins names "
                "the host it sends. Add the address it uses to "
                "server.allowed_hosts as addr:* (IPv4) or [addr]:* (IPv6) — a "
                "bare addr entry matches only a portless Host, so list both "
                "forms if both must work.",
                bind_host,
                derived or "none found",
            )
        else:
            logger.warning(
                "wildcard bind %r: Host allowlist derived from this host's own "
                "addresses (%s). A published/NAT address or a proxy hostname is "
                "invisible from inside the process, so if clients connect through "
                "one it must be listed in server.allowed_hosts as addr:* "
                "(IPv4) or [addr]:* (IPv6), unless server.allowed_origins "
                "names it — a bare addr entry matches only a portless Host, "
                "so list both forms if both must work.",
                bind_host,
                derived or "none found",
            )

    srv = build_server(server_instance)

    custom_routes = [
        Route("/health", _health(server_instance), methods=["GET"]),
        Route("/tools", _tools(server_instance), methods=["GET"]),
        # Starlette's router only redirects on the trailing-slash mismatch for
        # a route it already matched. Registered explicitly so POST /mcp/ does
        # not fall through to a 404 (and GET /mcp/ does not answer /mcp's 405).
        Route("/mcp/", _mcp_trailing_slash, methods=["GET", "POST", "DELETE"]),
        Route(
            "/download/{corpus}/{filename:path}",
            _download(server_instance),
            methods=["GET"],
        ),
        Route("/documents", _delete_documents(server_instance), methods=["DELETE"]),
    ]
    # The same one wrapper the SSE routes get below: build_app reads the token
    # once, so a later change to config.server.auth_token cannot change what a
    # built app accepts. /mcp/ stays unwrapped: a 308 redirect with no data of
    # its own, and /mcp is the SDK's guarded route.
    for route in custom_routes:
        if route.path != "/mcp/":
            route.app = _guard_asgi(route.app, auth_token)

    kwargs: dict[str, Any] = {
        "streamable_http_path": _STREAMABLE_HTTP_PATH,
        # Inline JSON responses (the hand-rolled POST /mcp did not stream).
        # Response mode is deliberately not changed in this phase.
        "json_response": True,
        "max_request_body_size": max_body_size,
        "transport_security": security,
        "custom_starlette_routes": custom_routes,
    }
    if auth_token:
        # ``token_verifier`` alone is NOT enough: streamable_http_app() wraps the
        # route in RequireAuthMiddleware whenever a verifier is passed, but only
        # installs the BearerAuthBackend that can validate it when ``auth`` is
        # also set. Without an AuthSettings every request 401s regardless of
        # the token. Issuer/resource point at this server because Guaipeca is
        # its own resource server with a single shared secret, not an
        # OAuth-delegating one.
        base_url = (
            f"http://{_host_authority(bind_host)}:"
            f"{port if port is not None else getattr(server_config, 'port', 8090)}"
        )
        kwargs["auth"] = AuthSettings(
            issuer_url=base_url,
            resource_server_url=base_url,
            required_scopes=None,
            # Our verifier does not set AccessToken.resource, and a
            # single-shared-secret server has no audience to enforce.
            validate_token_resource=False,
        )
        kwargs["token_verifier"] = _HmacTokenVerifier(auth_token)

    app = srv.streamable_http_app(**kwargs)

    # Legacy SSE transport. Its two routes are absolute (``/sse``,
    # ``/messages``), so they are appended to the SDK app's route table rather
    # than mounted under a prefix; wrapping the whole thing in
    # _CorsMiddleware() then applies CORS to them as well. The routes share one
    # wrapper around the SSE app, which re-applies our Bearer check because the
    # SDK built that app without our auth configuration (see _guard_asgi).
    sse_app = _build_sse_app(
        srv,
        max_body_size=max_body_size,
        transport_security=security,
    )
    # Wrapped, not mounted: Mount strips the matched prefix from
    # ``scope["path"]``, so the SDK's inner routes (which expect the absolute
    # "/sse") would stop matching, and ``route.app`` is the endpoint itself, not
    # the Starlette. Guarding per route keeps each endpoint's own semantics and
    # applies the Bearer check that sse_app() does not put on these two paths.
    for route in getattr(sse_app, "routes", ()):
        # Only the GET stream is marked deprecated: that is where a client
        # chooses to keep the connection. /messages carries the per-request
        # POSTs of a session already opened here, and repeated headers on
        # those would say nothing new.
        is_stream = getattr(route, "path", None) == "/sse"
        route.app = _guard_asgi(route.app, auth_token, deprecation_headers=is_stream)
        app.routes.append(route)

    # _HostMiddleware outside _CorsMiddleware: a rejected Host is 421 before
    # auth and before the origin policy (issue #59).
    return _HostMiddleware(
        _CorsMiddleware(app, auth_token, allowed_origins, guarded_paths=_GATE_B_PATHS), security
    )


# ---- uvicorn run loop -------------------------------------------------------

_PORT_ATTEMPTS = 5


def _probe_bind(host: str, port: int) -> None:
    """Bind and immediately release ``(host, port)`` to test availability.

    The address family and the sockaddr both come from ``getaddrinfo``, so
    ``::`` and ``::1`` are probed on ``AF_INET6`` instead of being refused by
    this probe's own family choice (issue #134). A host name resolves here and
    **every** record is bound, which is the question uvicorn's own bind asks:
    ``asyncio.create_server`` binds each record of the name in turn, so the
    server about to start fails on the first record that is busy. A probe that
    stopped at the first record it could bind passed a name whose IPv4 record
    was held, and uvicorn then exited 3 on that record (I1) — hence the whole
    set, not one member. A busy record on *any* family therefore means the port
    is unavailable to the server, and ``EADDRINUSE`` is raised unchanged so
    ``_pick_port`` advances it.

    ``EADDRNOTAVAIL``/``EAFNOSUPPORT`` skip to the next record exactly as
    ``asyncio.create_server`` does (bpo-30945), so a name whose record's family
    this host cannot bind is not a startup abort; that error is re-raised
    unchanged only when no record bound at all.

    Any other errno (``EADDRINUSE``, ``EACCES``, ...) is re-raised immediately,
    as before. A ``gaierror`` for a name that does not resolve propagates from
    ``getaddrinfo`` itself. There is an inherent race between this probe and
    uvicorn's own bind; a second process grabbing the port in between surfaces
    as uvicorn's ``sys.exit(3)``.

    An ``AF_INET6`` socket gets ``IPV6_V6ONLY`` set before ``bind``, as
    ``asyncio`` sets it on every socket it creates, so an IPv4-only listener
    on the same port is not a conflict for the IPv6 socket uvicorn will bind.
    """
    import socket

    last_error: OSError | None = None
    bound = False
    for family, socktype, proto, _canonname, sockaddr in socket.getaddrinfo(
        host, port, type=socket.SOCK_STREAM
    ):
        try:
            with socket.socket(family, socktype, proto) as sock:
                if family == socket.AF_INET6:
                    # A dual-stack probe asks a strictly stronger question than
                    # the v6-only socket base_events.create_server binds, and
                    # would move a ``::`` bind off a port uvicorn can take.
                    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind(sockaddr)
        except OSError as exc:
            if exc.errno not in (errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT):
                raise
            last_error = exc
            continue
        bound = True
    if not bound:
        if last_error is not None:
            raise last_error
        # Unreachable for a name that resolved: getaddrinfo raises instead of
        # answering with no record. Kept so the function cannot return silently.
        raise OSError(errno.EADDRNOTAVAIL, f"getaddrinfo returned no record for {host!r}")


def _pick_port(host: str, port: int) -> int:
    """First free port at ``port`` or the four above it."""
    actual_port = port
    for _ in range(_PORT_ATTEMPTS):
        try:
            _probe_bind(host, actual_port)
        except OSError as exc:
            if exc.errno not in (errno.EADDRINUSE, errno.EACCES):
                raise
            logger.warning(f"Port {actual_port} in use, trying {actual_port + 1}")
            actual_port += 1
            continue
        return actual_port
    raise RuntimeError(f"Could not find available port starting at {port}")


def serve(
    config: GuaipecaConfig,
    server_instance: GuaipecaMCPServer,
    host: str = "127.0.0.1",
    port: int = 8090,
) -> None:
    """Run :func:`build_app` under uvicorn until SIGTERM/SIGINT.

    Port-retry replaces the old hand-rolled loop; uvicorn's own bind failure calls
    ``sys.exit(3)``, which a retry cannot intercept, so the port is chosen
    before uvicorn starts. Shutdown is uvicorn's graceful path; see the module
    docstring and the migration plan for the native-thread caveat.
    """
    import uvicorn

    try:
        if isinstance(host, str) and "%" in host:
            config_host = getattr(getattr(config, "server", None), "host", None)
            key = "server.host" if config_host == host else "host= (overriding server.host)"
            raise ValueError(
                _zone_scoped_host_error(
                    host,
                    key,
                    allowed_hosts_key="server.allowed_hosts",
                )
            )
        actual_port = _pick_port(host, port)
        app = build_app(config, server_instance, host=host, port=actual_port)
    except ValueError as exc:
        # #74: build_app validates the configuration (a '*' in
        # allowed_origins, an unauthenticated public bind, ...); a raw
        # traceback is not a startup message, so print the error and exit 1,
        # the same shape cmd_serve uses for _check_bind_exposure. Only
        # ValueError: any other exception is a real bug and must not be
        # swallowed.
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    authority = _host_authority(host)
    logger.info(f"Starting Guaipeca MCP server (HTTP/Streamable) on {authority}:{actual_port}")
    print(
        f"Guaipeca MCP server listening on http://{authority}:{actual_port}",
        file=sys.stderr,
    )

    uvicorn_server = uvicorn.Server(
        uvicorn.Config(app, host=host, port=actual_port, log_level="info")
    )
    uvicorn_server.run()

    # uvicorn has exited after its graceful shutdown and closed the listener.
    # Native pools (ONNX/OpenMP in fastembed, OpenBLAS in numpy/faiss) park
    # threads with no stop API and are non-daemon; on Linux CPython does not
    # join them at interpreter shutdown, so falling off the end is expected to
    # be enough. Do NOT reintroduce os._exit(0): it hides a stuck shutdown
    # instead of fixing it. If the live SIGTERM check hangs, find the owning
    # thread first.
    logger.info("HTTP server stopped, exiting process")
