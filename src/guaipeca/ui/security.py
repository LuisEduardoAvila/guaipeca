"""Auth and browser hardening for the read-only UI.

The shared token is compared in constant time. A successful login creates an
opaque server-side session; the cookie only carries that id. Every response
gets a restrictive CSP and no-store caching, Host and same-origin POST checks
run before the route, and POST bodies are capped.
"""

from __future__ import annotations

import logging
from http.cookies import CookieError, SimpleCookie

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import RedirectResponse, Response

from guaipeca import origin_policy
from guaipeca.token_compare import FORM_ENCODING, compare_token, encode_secret

logger = logging.getLogger(__name__)

COOKIE_NAME = "guaipeca_ui_session"

DEFAULT_BODY_LIMIT = 64 * 1024
_SAFE_METHODS = ("GET", "HEAD")

CONTENT_SECURITY_POLICY = (
    "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
    "base-uri 'none'; frame-ancestors 'none'"
)


def token_matches(presented: str | None, expected: str | None) -> bool:
    """Constant-time comparison; any encoding problem fails closed."""
    if not presented or not expected:
        return False
    return compare_token(
        presented, encode_secret(expected), presented_encoding=FORM_ENCODING
    )


def _header_values(headers, name: str) -> list[str]:
    getlist = getattr(headers, "getlist", None)
    if getlist is not None:
        return getlist(name)
    value = headers.get(name)
    return [] if value is None else [value]


def is_same_origin_post(headers) -> bool:
    """True when a non-GET request is same-origin (or has no browser origin).

    A browser sends exactly one ``Origin`` on a cross-origin POST; a proxy can
    duplicate the header, so more than one is refused rather than guessed.
    ``http``/``https`` only, no userinfo, and the origin's netloc must equal the
    ``Host`` header. With no ``Origin`` (curl, a same-origin form on an old
    browser), a declared cross-site ``Sec-Fetch-Site`` is still refused.

    Parsing and the scheme set come from :mod:`guaipeca.origin_policy`; the
    ``null`` rule, the userinfo refusal and the netloc-equals-``Host``
    comparison are this surface's own decisions and stay here.
    """
    origins = _header_values(headers, "origin")
    if len(origins) > 1:
        return False
    # An opaque origin is sent as the literal string "null". Chrome does this
    # for a same-origin form submission reached through tailscale serve, while
    # still declaring Sec-Fetch-Site: same-origin (captured: Android Chrome 159
    # posting the login form). Refusing it locked every real browser out of the
    # documented tunnel while curl -- which sends no Origin at all -- passed,
    # so the whole defect was invisible to every probe we had.
    #
    # "null" is not a cross-origin claim: it carries no scheme, host or port,
    # so there is nothing to compare against Host. The declared fetch metadata
    # is what separates a same-origin form post from a cross-site one here, and
    # the session cookie is SameSite=Strict, so a genuinely cross-site submit
    # still arrives without credentials and cannot authenticate.
    if origins and origins[0].strip().lower() == "null":
        fetch_site = (headers.get("sec-fetch-site") or "").strip().lower()
        return fetch_site in ("same-origin", "none")
    if origins:
        parsed = origin_policy.parse_origin(origins[0])
        if parsed is None:
            return False
        if parsed.username is not None or parsed.password is not None:
            return False
        host = headers.get("host") or ""
        return bool(parsed.netloc) and parsed.netloc == host

    fetch_site = headers.get("sec-fetch-site")
    if fetch_site is None:
        return True
    return fetch_site.lower() in ("same-origin", "none")


def _session_id(headers) -> str | None:
    raw = headers.get("cookie")
    if not raw:
        return None
    jar = SimpleCookie()
    try:
        jar.load(raw)
    except CookieError:
        return None
    morsel = jar.get(COOKIE_NAME)
    return morsel.value if morsel is not None else None


class SecurityHeadersMiddleware:
    """Add CSP, nosniff, no-referrer, frame denial and no-store to every response."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["content-security-policy"] = CONTENT_SECURITY_POLICY
                headers["x-content-type-options"] = "nosniff"
                # ``same-origin`` rather than ``no-referrer``: a form POST from a document
                # served with ``no-referrer`` can arrive with an opaque
                # ``Origin: null``, which no ``form-action`` ``'self'`` value can
                # match, so the submission is refused client-side. ``same-origin``
                # still sends no referrer to any other origin; it only lets a
                # same-origin request carry its own Origin.
                headers["referrer-policy"] = "same-origin"
                headers["x-frame-options"] = "DENY"
                headers["cache-control"] = "no-store"
            await send(message)

        await self.app(scope, receive, send_with_headers)


class BodyLimitMiddleware:
    """Reject oversized POST/PUT/PATCH bodies before the route reads them.

    A declared ``Content-Length`` is rejected up front when it is invalid or
    too large. The actual byte stream is also bounded, so a request sent with
    ``Transfer-Encoding: chunked`` (and therefore no Content-Length) cannot
    stream an unbounded body past the cap. The bounded body is replayed to the
    inner app so handlers see a normal request.
    """

    def __init__(self, app, max_bytes: int = DEFAULT_BODY_LIMIT):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in ("POST", "PUT", "PATCH"):
            await self.app(scope, receive, send)
            return

        raw_length = Headers(scope=scope).get("content-length")
        if raw_length is not None:
            try:
                length = int(raw_length)
            except ValueError:
                length = -1
            if length < 0:
                await Response("Invalid Content-Length", status_code=400)(
                    scope, receive, send
                )
                return
            if length > self.max_bytes:
                await Response("Request body too large", status_code=413)(
                    scope, receive, send
                )
                return

        body = bytearray()
        more_body = True
        while more_body:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body.extend(message.get("body", b""))
            if len(body) > self.max_bytes:
                await Response("Request body too large", status_code=413)(
                    scope, receive, send
                )
                return
            more_body = message.get("more_body", False)

        replayed = False

        async def replay_receive():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {
                    "type": "http.request",
                    "body": bytes(body),
                    "more_body": False,
                }
            return {"type": "http.disconnect"}

        await self.app(scope, replay_receive, send)


class OriginCheckMiddleware:
    """Refuse cross-origin POSTs before auth and before the route."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (scope["type"] == "http"
                and scope["method"] not in _SAFE_METHODS
                and not is_same_origin_post(Headers(scope=scope))):
            await Response("Cross-origin request refused", status_code=403)(
                scope, receive, send
            )
            return
        await self.app(scope, receive, send)


class SessionAuthMiddleware:
    """Require a valid session cookie whenever a token is configured."""

    def __init__(self, app, *, token: str | None, sessions):
        self.app = app
        self.token = token
        self.sessions = sessions

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not self.token:
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        headers = Headers(scope=scope)
        if path == "/login" or self.sessions.valid(_session_id(headers)):
            await self.app(scope, receive, send)
            return
        if scope["method"] in _SAFE_METHODS:
            await RedirectResponse("/login", status_code=303)(scope, receive, send)
            return
        await Response("Unauthorized", status_code=401)(scope, receive, send)
