"""One constant-time comparison for the shared token (#210).

Both authenticated surfaces -- the MCP HTTP transport and the browser UI --
compare a presented value against one configured shared secret. The rule is
the same in both places: recover the bytes the caller actually holds, compare
them with :func:`hmac.compare_digest`, and fail closed when either side cannot
be encoded. This module is the only place that rule is written down.

The configured secret is UTF-8 on the wire, so :func:`encode_secret` is the one
place its encoding is decided; a caller that can cache the result (a class with
a constructor) caches it, and a caller with nowhere to cache (a plain function)
calls it per request. The two are the same encoding either way.

The presented value arrives in one of two representations, named by the
constants below and passed to :func:`compare_token` as ``presented_encoding``:

``HEADER_ENCODING`` (``"latin-1"``)
    An HTTP header value. Starlette decodes raw header bytes as latin-1, so
    encoding the value back with latin-1 recovers the exact bytes the client
    sent; encoding it as UTF-8 would double-encode a non-ASCII secret.
    ``surrogateescape`` keeps a value that cannot round-trip from raising -- it
    simply fails to match.

``FORM_ENCODING`` (``"utf-8"``)
    A decoded ``application/x-www-form-urlencoded`` field. The browser sent
    UTF-8 bytes and the framework decoded them as UTF-8, so the text re-encodes
    as UTF-8.

:func:`compare_token` does not raise for any input: a value it cannot encode is
a rejection. The length-timing residual of ``compare_digest`` is preserved,
not closed -- it stays documented at its measurement site,
:func:`guaipeca.mcp_sdk.http._check_bearer` (#43).
"""

from __future__ import annotations

import hmac

HEADER_ENCODING = "latin-1"
FORM_ENCODING = "utf-8"


def encode_secret(expected: str | None) -> bytes | None:
    """UTF-8 bytes for the configured secret, or ``None`` if it cannot be encoded.

    A secret that cannot be encoded can never match a token on the wire, so
    ``None`` is a permanent non-match and every caller fails closed. The value
    normally comes from the environment, which Python decodes with
    ``surrogateescape``: under a non-UTF-8 locale it can hold lone surrogates,
    and ``encode("utf-8")`` refuses those.
    """
    if expected is None:
        return None
    try:
        return expected.encode("utf-8")
    except (AttributeError, UnicodeEncodeError):
        return None


def compare_token(
    presented: str | None,
    expected_bytes: bytes | None,
    *,
    presented_encoding: str,
) -> bool:
    """Constant-time comparison of one presented value against the secret bytes.

    ``presented`` is in the representation the call site holds (see the module
    docstring); it is encoded with ``presented_encoding`` and ``surrogateescape``
    before the compare. ``expected_bytes`` is :func:`encode_secret`'s result.
    Returns ``False`` when the secret could not be encoded, and for any input it
    cannot encode -- this function does not raise.

    This is the only ``hmac.compare_digest`` call in ``src/``; do not add a
    second one.
    """
    if expected_bytes is None:
        return False
    try:
        return hmac.compare_digest(
            presented.encode(presented_encoding, "surrogateescape"),
            expected_bytes,
        )
    except (AttributeError, TypeError, UnicodeEncodeError, LookupError):
        return False
