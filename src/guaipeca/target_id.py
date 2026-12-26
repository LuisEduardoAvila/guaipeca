"""Target-id codec: format and parse ``gpc://`` ids and descriptors (guaipeca#259).

The grammar is the one in ``docs/domain-target-model-design.md`` §3.2::

    gpc://<corpus>/<kind>/<handle>
      corpus := a corpus name, percent-encoded where it holds any other byte
      kind   := corpus | document | section
      handle := the corpus name   (kind = corpus)
              | doc-<16 lowercase hex> (kind = document)
              | sec-<16 lowercase hex> (kind = section)

The corpus validator (``config.corpus_name_problem``) admits ``#``, ``?``, ``%``,
space and non-ASCII, so the corpus segment *must* be percent-encoded in both
positions of an id or ``urlparse`` reads ``?`` as a query and ``#`` as a
fragment.  Encoding happens once on format and decoding once on parse: a name
``a%23b`` encodes to ``a%2523b`` and decodes back to ``a%23b``, never to
``a#b``.

Descriptors are parsed from their delimiters, not from a character allowlist
(``note:205-216``): the corpus is the text before the first ``:``, and a
section fragment exists only when the text after the **last** ``#`` is a
section id.  A path that itself ends in ``#`` plus exactly 16 hex characters is
therefore indistinguishable from a path plus fragment and parses as the
latter; that residual ambiguity is documented behaviour, not a bug to fix here.

Refusals are values (:class:`CodecRefusal`), not exceptions, so a caller can
tell "malformed" apart from "well formed but unknown" — the registry answers
the second with a state and the first with ``invalid_argument``.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass
from urllib.parse import quote, unquote, urlsplit

TARGET_SCHEME = "gpc"

_KINDS = ("corpus", "document", "section")

_DOCUMENT_HANDLE_RE = re.compile(r"^doc-[0-9a-f]{16}$")
_SECTION_HANDLE_RE = re.compile(r"^sec-[0-9a-f]{16}$")
# The fragment form a descriptor may carry: a bare section id, or the
# chunker's unstructured section form (which never has a registry target).
_DESCRIPTOR_FRAGMENT_RE = re.compile(r"^([0-9a-f]{16}|unstructured:[0-9a-f]{16})$")

INVALID_ARGUMENT = "invalid_argument"


@dataclass(frozen=True)
class TargetId:
    """A parsed ``gpc://`` target id."""

    kind: str
    corpus: str
    handle: str


@dataclass(frozen=True)
class ParsedDescriptor:
    """A parsed ``<corpus>:<path>[#<section-id>]`` descriptor."""

    corpus: str
    path: str
    section_id: str | None = None


@dataclass(frozen=True)
class CodecRefusal:
    """The codec refused a value.  A value, never a raised traceback."""

    code: str
    message: str


def encode_corpus_segment(name: str) -> str:
    """Percent-encode a corpus name for the netloc (``safe=""``: every byte)."""
    return quote(name, safe="")


def decode_corpus_segment(segment: str) -> str:
    """Decode a netloc segment exactly once."""
    return unquote(segment)


def mint_document_handle() -> str:
    """A fresh 64-bit document handle: ``doc-`` plus 16 lowercase hex."""
    return f"doc-{secrets.token_hex(8)}"


def section_handle(document_handle: str, heading: str) -> str:
    """``sec-`` + ``sha256(<document handle> + ':' + <## heading>)[:16]``."""
    # A recycled heading re-mints the same id, so a pre-recycle id can come to
    # name the newer section: inherent to the formula R1#8 pins, not a defect.
    raw = f"{document_handle}:{heading}"
    return f"sec-{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]}"


def is_document_handle(value: str) -> bool:
    return bool(_DOCUMENT_HANDLE_RE.match(value))


def is_section_handle(value: str) -> bool:
    return bool(_SECTION_HANDLE_RE.match(value))


def format_target_id(kind: str, corpus: str, handle: str | None = None) -> str:
    """Format a target id from ``(kind, corpus, handle)``.

    ``handle`` is required for ``document``/``section`` and defaults to the
    corpus name for ``corpus`` (the grammar's own rule).
    """
    if kind not in _KINDS:
        raise ValueError(f"unknown target kind: {kind!r}")
    if kind == "corpus":
        raw_handle = corpus if handle is None else handle
        return (
            f"{TARGET_SCHEME}://{encode_corpus_segment(corpus)}"
            f"/corpus/{encode_corpus_segment(raw_handle)}"
        )
    if handle is None:
        raise ValueError(f"a {kind} target id needs a handle")
    if kind == "document" and not is_document_handle(handle):
        raise ValueError(f"invalid document handle: {handle!r}")
    if kind == "section" and not is_section_handle(handle):
        raise ValueError(f"invalid section handle: {handle!r}")
    return f"{TARGET_SCHEME}://{encode_corpus_segment(corpus)}/{kind}/{handle}"


def parse_target_id(value: str) -> TargetId | CodecRefusal:
    """Parse a ``gpc://`` id, or return a :class:`CodecRefusal`."""
    if not isinstance(value, str) or not value:
        return CodecRefusal(INVALID_ARGUMENT, "target id is empty")
    split = urlsplit(value)
    if split.scheme != TARGET_SCHEME:
        return CodecRefusal(
            INVALID_ARGUMENT,
            f"target id must use the {TARGET_SCHEME}:// scheme: {value!r}",
        )
    if not split.netloc:
        return CodecRefusal(INVALID_ARGUMENT, f"target id has no corpus: {value!r}")
    if split.query or split.fragment:
        # A `?` or `#` here is one that survived the corpus segment's encoding,
        # so it belongs to a malformed id rather than to a corpus name.
        return CodecRefusal(
            INVALID_ARGUMENT, f"target id has a stray query or fragment: {value!r}"
        )

    segments = split.path.split("/")
    if len(segments) != 3 or segments[0] != "":
        return CodecRefusal(
            INVALID_ARGUMENT,
            f"target id path must be /<kind>/<handle>: {value!r}",
        )
    _, kind, raw_handle = segments
    if kind not in _KINDS:
        return CodecRefusal(INVALID_ARGUMENT, f"unknown target kind: {kind!r}")
    if not raw_handle:
        return CodecRefusal(INVALID_ARGUMENT, f"target id has no handle: {value!r}")

    corpus = decode_corpus_segment(split.netloc)

    if kind == "corpus":
        handle = decode_corpus_segment(raw_handle)
        if handle != corpus:
            # The grammar fixes a corpus target's handle to the corpus name
            # (``note:145-156``); ``gpc://alpha/corpus/beta`` names nothing.
            return CodecRefusal(
                INVALID_ARGUMENT,
                f"a corpus target's handle must be the corpus name: {value!r}",
            )
        return TargetId(kind=kind, corpus=corpus, handle=handle)
    if kind == "document":
        if not is_document_handle(raw_handle):
            return CodecRefusal(
                INVALID_ARGUMENT, f"invalid document handle: {raw_handle!r}"
            )
        return TargetId(kind=kind, corpus=corpus, handle=raw_handle)
    if not is_section_handle(raw_handle):
        return CodecRefusal(
            INVALID_ARGUMENT, f"invalid section handle: {raw_handle!r}"
        )
    return TargetId(kind=kind, corpus=corpus, handle=raw_handle)


def parse_descriptor(value: str) -> ParsedDescriptor | CodecRefusal:
    """Parse ``<corpus>:<path>[#<section-id>]``, or return a refusal."""
    if not isinstance(value, str) or not value:
        return CodecRefusal(INVALID_ARGUMENT, "descriptor is empty")
    if ":" not in value:
        return CodecRefusal(
            INVALID_ARGUMENT,
            f"descriptor must be '<corpus>:<path>': {value!r}",
        )
    corpus, remainder = value.split(":", 1)
    if not corpus:
        return CodecRefusal(INVALID_ARGUMENT, f"descriptor has no corpus: {value!r}")
    if not remainder:
        return CodecRefusal(INVALID_ARGUMENT, f"descriptor has no path: {value!r}")

    section_id = None
    path = remainder
    hash_index = remainder.rfind("#")
    if hash_index != -1:
        suffix = remainder[hash_index + 1:]
        if _DESCRIPTOR_FRAGMENT_RE.match(suffix):
            section_id = suffix
            path = remainder[:hash_index]
    if not path:
        return CodecRefusal(INVALID_ARGUMENT, f"descriptor has no path: {value!r}")
    return ParsedDescriptor(corpus=corpus, path=path, section_id=section_id)
