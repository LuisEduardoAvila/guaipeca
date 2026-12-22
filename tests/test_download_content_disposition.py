"""Route-level acceptance tests for the download ``Content-Disposition`` header.

Issue #207: the header used to be built by string interpolation, so a stored
filename containing a quote, a backslash, a semicolon or a non-ASCII character
broke it or landed under the wrong name.

The header is the only barrier between a stored name — ``uploads.py`` performs
no character-class check, so the route's input domain includes ``"``, ``;``,
``\\``, CR and non-ASCII — and the response. These tests therefore drive the
real app built by :func:`guaipeca.mcp_sdk.http.build_app` and assert on the
response alone, decoded by the strict RFC 9110 / RFC 6266 / RFC 5987 reader
implemented below.

``tests/test_mcp_sdk_http.py`` is reused unmodified (its ``StubMCPServer`` and
``_make_client``): criterion 5 requires that file to pass exactly as it stands.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, unquote_to_bytes

import pytest

# Ensure project root is on sys.path (same preamble as the other HTTP tests)
PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from tests.test_mcp_sdk_http import StubMCPServer, _make_client

DOCS = "/download/docs/"


# ---- Strict RFC 9110 / RFC 6266 / RFC 5987 reader ---------------------------


class InvalidDisposition(ValueError):
    """The header value is not a grammar-valid ``Content-Disposition``."""


@dataclass(frozen=True)
class ParsedDisposition:
    disposition: str
    raw_params: dict[str, str]
    params: dict[str, str]
    filename: str | None


def _split_params(value: str) -> list[str]:
    """Split on ``;`` outside quoted-strings, honouring ``\\`` escapes."""
    parts: list[str] = []
    buf: list[str] = []
    in_quotes = False
    i = 0
    while i < len(value):
        ch = value[i]
        if in_quotes and ch == "\\" and i + 1 < len(value):
            buf.append(ch)
            buf.append(value[i + 1])
            i += 2
            continue
        if ch == '"':
            in_quotes = not in_quotes
            buf.append(ch)
        elif ch == ";" and not in_quotes:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return parts


def _unquote(raw: str) -> str:
    """Unescape an RFC 9110 §5.6.2 quoted-string, or accept a bare token."""
    if not (len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"'):
        if '"' in raw:
            raise InvalidDisposition(f"bare '\"' in parameter value: {raw!r}")
        return raw
    inner, out, i = raw[1:-1], [], 0
    while i < len(inner):
        ch = inner[i]
        if ch == '"':
            raise InvalidDisposition(f"unescaped '\"' inside quoted value: {raw!r}")
        if ch == "\\":
            if i + 1 >= len(inner):
                raise InvalidDisposition(f"dangling quoted-pair: {raw!r}")
            out.append(inner[i + 1])
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def parse(value: str) -> ParsedDisposition:
    """Parse a ``Content-Disposition`` value, or raise ``InvalidDisposition``."""
    if "\r" in value or "\n" in value or any(ord(ch) < 0x20 for ch in value):
        raise InvalidDisposition("control character in header value")
    parts = _split_params(value)
    disposition = parts[0].strip().lower()
    if not disposition or "=" in disposition:
        raise InvalidDisposition(f"not a disposition: {parts[0]!r}")
    raw_params: dict[str, str] = {}
    params: dict[str, str] = {}
    for chunk in parts[1:]:
        if not chunk.strip():
            continue
        name, sep, raw = chunk.strip().partition("=")
        if not sep:
            raise InvalidDisposition(f"parameter without value: {chunk!r}")
        key = name.strip().lower()
        raw_params[key] = raw.strip()
        params[key] = _unquote(raw.strip())
    if "filename*" in params:
        charset, _, rest = params["filename*"].partition("'")
        _lang, _, encoded = rest.partition("'")
        filename = unquote_to_bytes(encoded).decode(charset or "utf-8")
    else:
        filename = params.get("filename")
    return ParsedDisposition(disposition, raw_params, params, filename)


def filename_param_count(parsed: ParsedDisposition) -> int:
    """One *logical* filename parameter, however expressed (``filename`` / ``filename*``)."""
    return int("filename" in parsed.params) + int("filename*" in parsed.params)


# ---- Decoder oracle ---------------------------------------------------------

INVALID = object()

_ESCAPED_BACKSLASH = 'attachment; filename="back' + "\\" * 2 + 'slash.md"'
_BASE_BACKSLASH = 'attachment; filename="back' + "\\" + 'slash.md"'
_ESCAPED_QUOTE = 'attachment; filename="quote' + '\\"' + 'name.md"'
_DUAL_PARAMS = (
    'attachment; filename="quote' + '\\"' + 'name.md"; '
    "filename*=utf-8''quote%22name.md"
)

_DECODER_CASES = [
    (
        "base / doc.md (criterion 5 control)",
        'attachment; filename="doc.md"',
        "doc.md",
        1,
    ),
    (
        "base / quote",
        'attachment; filename="quote"name.md"',
        INVALID,
        None,
    ),
    ("base / backslash", _BASE_BACKSLASH, "backslash.md", 1),
    (
        "base / non-ascii wire latin-1",
        b'attachment; filename="r\xe9sum\xe9-caf\xe9.md"'.decode("latin-1"),
        "résumé-café.md",
        1,
    ),
    (
        "base / semi",
        'attachment; filename="semi;colon.md"',
        "semi;colon.md",
        1,
    ),
    ("escaped / backslash (compliant)", _ESCAPED_BACKSLASH, "back\\slash.md", 1),
    ("escaped / quote (compliant)", _ESCAPED_QUOTE, 'quote"name.md', 1),
    (
        "rfc5987 / quote",
        "attachment; filename*=utf-8''quote%22name.md",
        'quote"name.md',
        1,
    ),
    (
        "rfc5987 / non-ascii",
        "attachment; filename*=utf-8''r%C3%A9sum%C3%A9-caf%C3%A9.md",
        "résumé-café.md",
        1,
    ),
    (
        "rfc5987 / semi",
        "attachment; filename*=utf-8''semi%3Bcolon.md",
        "semi;colon.md",
        1,
    ),
    (
        "rfc5987 / backslash",
        "attachment; filename*=utf-8''back%5Cslash.md",
        "back\\slash.md",
        1,
    ),
    (
        "dual filename + filename* (both-parameter fix)",
        _DUAL_PARAMS,
        'quote"name.md',
        2,
    ),
    (
        "semicolon inside quoted value",
        'attachment; filename="a;b.md"',
        "a;b.md",
        1,
    ),
]


@pytest.mark.parametrize(
    ("value", "expected", "expected_count"),
    [case[1:] for case in _DECODER_CASES],
    ids=[case[0] for case in _DECODER_CASES],
)
def test_decoder_matches_the_specified_cases(value, expected, expected_count):
    try:
        parsed = parse(value)
    except InvalidDisposition:
        parsed = None

    if expected is INVALID:
        assert parsed is None, f"{value!r} parsed to {parsed.filename!r}, expected INVALID"
        return

    assert parsed is not None, f"{value!r} was rejected, expected {expected!r}"
    assert parsed.disposition == "attachment"
    assert parsed.filename == expected
    assert filename_param_count(parsed) == expected_count


# ---- Route-level predicates --------------------------------------------------


def _get(tmp_path, stored: str):
    """Serve ``stored`` from a tracked temp corpus and GET it through the route."""
    path = tmp_path / stored
    path.write_text("hello", encoding="utf-8")
    stub = StubMCPServer(corpus_dir=str(tmp_path), tracked_paths=[str(path)])
    with _make_client(stub)[0] as test_client:
        return test_client.get(DOCS + quote(stored))


def _assert_single_logical_filename(value: str, stored: str) -> None:
    """D1 + D2: one logical filename parameter that decodes to the stored name."""
    parsed = parse(value)
    assert parsed.disposition == "attachment"
    count = filename_param_count(parsed)
    assert 1 <= count <= 2, f"{count} filename parameters in {value!r}"
    assert parsed.filename == stored, f"{parsed.filename!r} != {stored!r} in {value!r}"
    if count == 2:
        # The ASCII fallback may not break the grammar (D1 step 4).
        raw = parsed.raw_params["filename"]
        if raw.startswith('"'):
            assert raw.endswith('"') and len(raw) >= 2, raw
        else:
            assert '"' not in raw, raw


def _header_names(response) -> set[str]:
    return {name.lower() for name in response.headers}


def test_criterion_1_quote_in_stored_name(tmp_path):
    """A stored ``quote"name.md`` recovers from the header, with no bare ``"``."""
    stored = 'quote"name.md'
    response = _get(tmp_path, stored)

    assert response.status_code == 200
    assert response.text == "hello"
    _assert_single_logical_filename(response.headers["content-disposition"], stored)


def test_criterion_2_non_ascii_stored_name(tmp_path):
    """A stored ``résumé-café.md`` arrives as an ASCII header that decodes back."""
    stored = "résumé-café.md"
    response = _get(tmp_path, stored)

    assert response.status_code == 200
    value = response.headers["content-disposition"]
    assert value.isascii(), f"header value is not ASCII: {value!r}"
    _assert_single_logical_filename(value, stored)


@pytest.mark.parametrize("stored", ["semi;colon.md", "back\\slash.md"])
def test_criterion_3_delimiter_and_escape_names(tmp_path, stored):
    """``;`` and ``\\`` in a stored name survive to the recovered filename."""
    response = _get(tmp_path, stored)

    assert response.status_code == 200
    _assert_single_logical_filename(response.headers["content-disposition"], stored)


def test_criterion_4_crlf_name_cannot_inject(tmp_path):
    """The issue's CRLF name cannot add a header: the route refuses it."""
    stored = "crlf\r\nX-Evil: 1.md"
    response = _get(tmp_path, stored)

    assert "x-evil" not in _header_names(response)
    assert response.status_code == 404


def test_criterion_4_cr_only_name_is_encoded_or_refused(tmp_path):
    """The CR-only member of the class reaches the header, so it must be neutralised."""
    stored = "crlf\rX-Evil.md"
    response = _get(tmp_path, stored)

    assert "x-evil" not in _header_names(response)
    if response.status_code == 200:
        value = response.headers["content-disposition"]
        assert not any(ord(ch) < 0x20 for ch in value), repr(value)
        _assert_single_logical_filename(value, stored)
    else:
        assert 400 <= response.status_code < 500, response.status_code
