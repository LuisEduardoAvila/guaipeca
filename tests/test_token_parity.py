"""Parity matrix for the three shared-token call sites (#210).

One logical token, three call sites, three representations. Every row is fed to
all three sites and the verdicts are compared. The rows that are not equivalent
by design are named, asserted as their documented result, and marked
``intentional-difference`` instead of being reported as parity failures.

Representation mapping (the acceptance criterion's own): a header-path value is
the token's UTF-8 wire bytes decoded as latin-1 -- that is what Starlette hands
``_check_bearer`` and what the SDK hands ``verify_token``; a form-path value is
the token text, which ``token_matches`` encodes as UTF-8 because it came from a
urlencoded body the framework decoded as UTF-8.

No exception may escape any call site for any row: ``_site_verdicts`` runs each
call and turns a raise into a failure that names the row, the site and the
input. The base revision raised ``UnicodeEncodeError`` from the presented-side
encode on a synthetic non-latin-1 header value; that case is
``test_synthetic_non_latin1_header_value_does_not_raise``.
"""

from __future__ import annotations

import asyncio

import pytest
from starlette.requests import Request

from guaipeca.mcp_sdk.http import _HmacTokenVerifier, _check_bearer
from guaipeca.token_compare import FORM_ENCODING, HEADER_ENCODING
from guaipeca.ui.security import token_matches

SECRET = "s3cret"

# M1: row id, configured secret, logical token, expected accept on all three.
MATRIX = [
    ("M1-01-empty-token", SECRET, "", False),
    ("M1-02-whitespace-only-token", SECRET, "   ", False),
    ("M1-03-ascii-token-correct", SECRET, "s3cret", True),
    ("M1-04-wrong-value-same-length", SECRET, "s3cr3t", False),
    ("M1-05-wrong-length", SECRET, "s3cret-longer", False),
    ("M1-06-non-ascii-presented-ascii-secret", SECRET, "caf\u00e9", False),
    ("M1-07-non-ascii-secret-correct", "caf\u00e9", "caf\u00e9", True),
    ("M1-08-lone-surrogate", SECRET, "\udcff", False),
    ("M1-09-non-latin-1-logical-token", SECRET, "don\u2019t", False),
]


def _wire(token: str) -> str:
    """The header-path value: the token's UTF-8 wire bytes, decoded latin-1.

    ``surrogateescape`` is the same codec pair the helper uses, so a lone
    surrogate reaches the call site as the single byte it would be on the wire
    (``\\udcff`` -> ``0xFF`` -> ``"\u00ff"``).
    """
    return token.encode("utf-8", "surrogateescape").decode("latin-1")


def _request(header_value: str) -> Request:
    """A request whose raw Authorization bytes are ``header_value`` as latin-1."""
    return Request(
        {
            "type": "http",
            "headers": [(b"authorization", b"Bearer " + header_value.encode("latin-1"))],
        }
    )


class _StubRequest:
    """A request whose Authorization value is a str, not wire bytes."""

    def __init__(self, header: str) -> None:
        self.headers = {"authorization": header}


def _site_verdicts(row_id: str, secret: str | None, token: str) -> dict[str, bool]:
    """Every call site's verdict for one logical token, exception-aware."""
    calls = {
        "verify_token": lambda: asyncio.run(
            _HmacTokenVerifier(secret).verify_token(_wire(token))
        )
        is not None,
        "_check_bearer": lambda: _check_bearer(_request(_wire(token)), secret),
        "token_matches": lambda: token_matches(token, secret),
    }
    verdicts: dict[str, bool] = {}
    for site, call in calls.items():
        try:
            verdicts[site] = call()
        except Exception as exc:  # noqa: BLE001 - the row must fail, not error
            pytest.fail(f"{row_id}: {site} raised {type(exc).__name__}: {exc}")
    return verdicts


@pytest.mark.parametrize(
    "row_id, secret, token, expected_accept",
    MATRIX,
    ids=[row[0] for row in MATRIX],
)
def test_three_call_sites_agree(row_id, secret, token, expected_accept):
    verdicts = _site_verdicts(row_id, secret, token)
    context = f"{row_id}: token={token!r} secret={secret!r} verdicts={verdicts}"
    assert len(set(verdicts.values())) == 1, f"call sites disagree -- {context}"
    for site, verdict in verdicts.items():
        assert verdict is expected_accept, f"{site} returned {verdict} -- {context}"


def test_representations_are_the_documented_ones():
    """The two representations are named constants, not per-call choices."""
    assert HEADER_ENCODING == "latin-1"
    assert FORM_ENCODING == "utf-8"


def test_synthetic_non_latin1_header_value_does_not_raise():
    """The one header input a request cannot carry: reject, do not raise.

    Starlette decodes header bytes as latin-1, so no real request hands these
    call sites text above U+00FF. Handing the logical token straight through is
    the synthetic case the base revision turned into a ``UnicodeEncodeError``
    from the presented-side encode; the contract now is a rejection (#210).
    """
    logical = "don\u2019t"
    assert _check_bearer(_StubRequest("Bearer " + logical), SECRET) is False
    assert asyncio.run(_HmacTokenVerifier(SECRET).verify_token(logical)) is None


def test_m1_10_unset_secret_is_an_intentional_difference():
    """A falsy configured secret disables the MCP routes and refuses the UI.

    Documented call-site results, not a parity failure: ``_check_bearer``
    returns ``True`` before comparing ("auth disabled"), ``token_matches``
    refuses (the UI cannot log anyone in without a secret), and the verifier is
    not constructed in this configuration at all -- ``build_app`` only passes a
    ``token_verifier`` under its ``if auth_token:`` guard.
    """
    request = _request("s3cret")
    assert _check_bearer(request, None) is True
    assert _check_bearer(request, "") is True
    assert token_matches("s3cret", None) is False
    assert token_matches("s3cret", "") is False


def test_m1_11_unencodable_secret_is_an_intentional_difference():
    """A secret that cannot be UTF-8 encoded fails closed at every call site.

    All three reject, so this is not a behavioural difference; the three reach
    it by their documented routes -- the verifier caches ``None`` at
    construction time, ``_check_bearer`` encodes per call, ``token_matches``
    delegates to the same helper.
    """
    bad_secret = "\udcff"
    assert asyncio.run(_HmacTokenVerifier(bad_secret).verify_token("x")) is None
    assert _check_bearer(_request("x"), bad_secret) is False
    assert token_matches("x", bad_secret) is False
