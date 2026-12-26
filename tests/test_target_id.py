"""Target-id codec (guaipeca#259, R1#1).

The id grammar is ``gpc://<corpus>/<kind>/<handle>``.  The corpus validator
admits ``#``, ``?``, ``%``, space and non-ASCII, so the corpus segment must be
percent-encoded or ``urlparse`` reads the name's ``?`` as a query and its ``#``
as a fragment.  The accept list below is the execution-derived sample from the
plan (§6), not a specification: round-tripping every name in it is what makes a
four-character encoder fail.
"""

from __future__ import annotations

import hashlib
import re
from urllib.parse import urlparse

import pytest

from guaipeca import target_id as tid

# Accepted by ``config.corpus_name_problem`` at the pin (plan §6), plus the
# refusal-collision names the plan pins.  The 200-character name is spelled out
# in the test that needs it.
ACCEPTED_NAMES = [
    "epm-docs",
    "p259",
    "a_b",
    "a b",
    "a#b",
    "a?b",
    "a%b",
    "a%23b",
    "...",
    ".hidden",
    "-leading",
    "UPPER",
    "caf\u00e9",
    "\u65e5\u672c\u8a9e",
    "a#b?c%d e",
    "a#0000000000000000",
    "a b#c?d%e",
    "a=b",
    "a&b",
    "a;b",
    "a+b",
]

DOC_HANDLE = "doc-0123456789abcdef"
SEC_HANDLE = "sec-0123456789abcdef"


@pytest.mark.parametrize("name", ACCEPTED_NAMES)
def test_document_id_round_trips_the_corpus_name_exactly(name):
    value = tid.format_target_id("document", name, DOC_HANDLE)
    parsed = tid.parse_target_id(value)
    assert isinstance(parsed, tid.TargetId), parsed
    assert parsed.kind == "document"
    assert parsed.corpus == name
    assert parsed.handle == DOC_HANDLE


@pytest.mark.parametrize("name", ACCEPTED_NAMES)
def test_section_id_round_trips_the_corpus_name_exactly(name):
    value = tid.format_target_id("section", name, SEC_HANDLE)
    parsed = tid.parse_target_id(value)
    assert isinstance(parsed, tid.TargetId), parsed
    assert parsed.kind == "section"
    assert parsed.corpus == name
    assert parsed.handle == SEC_HANDLE


@pytest.mark.parametrize("name", ACCEPTED_NAMES)
def test_corpus_id_round_trips_the_corpus_name_exactly(name):
    value = tid.format_target_id("corpus", name)
    parsed = tid.parse_target_id(value)
    assert isinstance(parsed, tid.TargetId), parsed
    assert parsed.kind == "corpus"
    assert parsed.corpus == name
    assert parsed.handle == name


def test_a_corpus_id_whose_handle_is_not_the_corpus_name_is_refused():
    """The grammar fixes a corpus target's handle to the corpus name (F-8)."""
    result = tid.parse_target_id("gpc://alpha/corpus/beta")
    assert isinstance(result, tid.CodecRefusal), result
    assert result.code == tid.INVALID_ARGUMENT
    assert result.message

    # The comparison is on the decoded segment, so an escaped spelling of the
    # corpus name is the corpus name.
    parsed = tid.parse_target_id("gpc://alpha/corpus/%61lpha")
    assert isinstance(parsed, tid.TargetId), parsed
    assert parsed.handle == "alpha"


def test_a_200_character_corpus_name_round_trips():
    name = "x" * 200
    parsed = tid.parse_target_id(tid.format_target_id("document", name, DOC_HANDLE))
    assert isinstance(parsed, tid.TargetId)
    assert parsed.corpus == name


def test_decoding_happens_exactly_once():
    """``a%23b`` and ``a#b`` are both accepted and must stay distinct."""
    escaped = tid.format_target_id("document", "a#b", DOC_HANDLE)
    literal = tid.format_target_id("document", "a%23b", DOC_HANDLE)
    assert escaped != literal

    assert tid.parse_target_id(escaped).corpus == "a#b"
    assert tid.parse_target_id(literal).corpus == "a%23b"

    # A single decode of the encoded literal yields the literal, never the
    # name it would decode to a second time.
    assert "%2523" in literal
    assert tid.decode_corpus_segment(tid.encode_corpus_segment("a%23b")) == "a%23b"


@pytest.mark.parametrize("name", ["a#b", "a?b", "a b", "caf\u00e9", "a#b?c%d e"])
def test_urlparse_reads_the_kind_and_handle_from_the_path(name):
    value = tid.format_target_id("document", name, DOC_HANDLE)
    split = urlparse(value)
    assert split.netloc == tid.encode_corpus_segment(name)
    assert split.path == f"/document/{DOC_HANDLE}"
    # Neither the name's '#' nor its '?' may terminate the netloc.
    assert split.fragment == ""
    assert split.query == ""
    if "#" in name:
        assert "%23" in split.netloc
    if "?" in name:
        assert "%3F" in split.netloc
    assert " " not in split.netloc
    assert all(ord(ch) < 128 for ch in split.netloc)


def test_the_three_kind_forms_match_the_criterion():
    document = tid.format_target_id("document", "epm-docs", DOC_HANDLE)
    section = tid.format_target_id("section", "epm-docs", SEC_HANDLE)
    corpus = tid.format_target_id("corpus", "epm-docs")

    assert re.fullmatch(
        r"gpc://epm-docs/document/doc-[0-9a-f]{16}", document
    ), document
    assert re.fullmatch(
        r"gpc://epm-docs/section/sec-[0-9a-f]{16}", section
    ), section
    assert corpus == "gpc://epm-docs/corpus/epm-docs"


def test_minted_document_handle_has_the_documented_form():
    handle = tid.mint_document_handle()
    assert re.fullmatch(r"doc-[0-9a-f]{16}", handle), handle
    assert handle != tid.mint_document_handle()


def test_section_handle_is_the_documented_formula():
    handle = tid.mint_document_handle()
    expected = "sec-" + hashlib.sha256(
        (handle + ":Budget").encode()
    ).hexdigest()[:16]
    assert tid.section_handle(handle, "Budget") == expected


# ---------------------------------------------------------------------------
# Descriptors: parsed from delimiters, not from a character allowlist
# ---------------------------------------------------------------------------


def test_descriptor_without_a_fragment_is_a_path():
    parsed = tid.parse_descriptor("epm-docs:/data/epm/report-2026.md")
    assert isinstance(parsed, tid.ParsedDescriptor)
    assert parsed.corpus == "epm-docs"
    assert parsed.path == "/data/epm/report-2026.md"
    assert parsed.section_id is None


def test_descriptor_with_a_16_hex_fragment_is_a_section():
    parsed = tid.parse_descriptor("epm-docs:/data/epm/report-2026.md#100d832c51267fe9")
    assert parsed.section_id == "100d832c51267fe9"
    assert parsed.path == "/data/epm/report-2026.md"


def test_descriptor_with_an_unstructured_fragment_is_a_section():
    parsed = tid.parse_descriptor(
        "epm-docs:/data/epm/report-2026.md#unstructured:100d832c51267fe9"
    )
    assert parsed.section_id == "unstructured:100d832c51267fe9"
    assert parsed.path == "/data/epm/report-2026.md"


def test_descriptor_corpus_is_the_text_before_the_first_colon():
    parsed = tid.parse_descriptor("a#b?c%d e:/docs/x.md")
    assert parsed.corpus == "a#b?c%d e"
    assert parsed.path == "/docs/x.md"


def test_a_hash_not_followed_by_a_section_id_is_part_of_the_path():
    parsed = tid.parse_descriptor("corpus:/docs/x.md#notahex")
    assert parsed.section_id is None
    assert parsed.path == "/docs/x.md#notahex"


def test_the_documented_residual_ambiguity_is_documented_behaviour():
    """A path ending in '#' + 16 hex parses as a path plus fragment (note:210-216)."""
    parsed = tid.parse_descriptor("corpus:/docs/x.md#100d832c51267fe9")
    assert parsed.path == "/docs/x.md"
    assert parsed.section_id == "100d832c51267fe9"


def test_the_last_hash_decides_the_fragment():
    parsed = tid.parse_descriptor("corpus:/docs/a#b.md#100d832c51267fe9")
    assert parsed.path == "/docs/a#b.md"
    assert parsed.section_id == "100d832c51267fe9"


# ---------------------------------------------------------------------------
# Refusals are values, not escaping tracebacks
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "",
        "not-an-id",
        "http://corpus/document/doc-0123456789abcdef",
        "gpc://corpus/unknown/doc-0123456789abcdef",
        "gpc://corpus/document/doc-0123456789ABCDEF",
        "gpc://corpus/document/doc-0123456789abcde",
        "gpc://corpus/document/doc-0123456789abcdef/extra",
        "gpc://corpus/document/",
        "gpc:///document/doc-0123456789abcdef",
        "gpc://corpus/section/sec-0123456789abcdef?x=1",
    ],
)
def test_malformed_ids_are_refused_as_values(value):
    result = tid.parse_target_id(value)
    assert isinstance(result, tid.CodecRefusal), result
    assert result.code == tid.INVALID_ARGUMENT
    assert result.message


@pytest.mark.parametrize(
    "value",
    ["", "no-colon", ":path", "corpus:"],
)
def test_malformed_descriptors_are_refused_as_values(value):
    result = tid.parse_descriptor(value)
    assert isinstance(result, tid.CodecRefusal), result
    assert result.code == tid.INVALID_ARGUMENT


def test_a_well_formed_id_is_distinguishable_from_a_malformed_one():
    """A refusal is a value, so 'malformed' never looks like 'not found'."""
    well_formed = tid.parse_target_id(
        "gpc://corpus/document/doc-0123456789abcdef"
    )
    malformed = tid.parse_target_id("gpc://corpus/document/nope")
    assert isinstance(well_formed, tid.TargetId)
    assert isinstance(malformed, tid.CodecRefusal)
