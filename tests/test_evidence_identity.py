"""Unit tests for tools/evidence_identity.py (#275, AC6(d) and AC7).

Each case names the one-line break it catches, so a later edit that weakens a
case is visible in the docstring rather than silently still green.
"""

from __future__ import annotations

import inspect
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import evidence_identity as ei

CORPUS = "docs"
HEX = "0123456789abcdef"


def test_chunk_grain_keeps_one_prefix():
    """chunk_id 'docs:<hex>' -> 'docs:<hex>'; the row keeps the prefixed id.

    Break caught: composing ``f"{corpus}:{chunk_id}`` without stripping.
    """
    result = {"chunk_id": f"{CORPUS}:{HEX}", "section_id": "abc", "source_path": "a.md"}
    assert ei.identity_id(result, grain="chunk", corpus=CORPUS) == f"{CORPUS}:{HEX}"
    row = ei.row(result, grain="chunk", corpus=CORPUS, rank=1)
    assert row["chunk_id"] == f"{CORPUS}:{HEX}"
    assert row["section_id"] == "abc"
    assert row["identity_id"] == f"{CORPUS}:{HEX}"


def test_chunk_grain_doubled_prefix_yields_a_single_prefix():
    """A chunk_id carrying the prefix twice still composes to one prefix.

    Break caught: stripping every occurrence, or re-prefixing without
    stripping. The module documents normalise-once; this pins that choice.
    """
    result = {"chunk_id": f"{CORPUS}:{CORPUS}:{HEX}"}
    assert ei.identity_id(result, grain="chunk", corpus=CORPUS) == f"{CORPUS}:{HEX}"


def test_chunk_grain_bare_id_gains_the_prefix():
    """An already-stripped id gains exactly one prefix.

    Break caught: returning the bare id when no colon is present, which would
    make a chunk identity unqualified.
    """
    result = {"chunk_id": HEX}
    assert ei.identity_id(result, grain="chunk", corpus=CORPUS) == f"{CORPUS}:{HEX}"


def test_section_grain_unstructured_keeps_two_colons():
    """A section id that is itself 'unstructured:<hex>' composes with two colons.

    Break caught: collapsing or rewriting a colon inside the bare section id,
    or composing from chunk_id at section grain.
    """
    result = {"section_id": "unstructured:6d18b25412cd2a12", "chunk_id": f"{CORPUS}:{HEX}"}
    assert (
        ei.identity_id(result, grain="section", corpus=CORPUS)
        == f"{CORPUS}:unstructured:6d18b25412cd2a12"
    )


def test_section_grain_missing_section_id_is_null_and_missing():
    """A None section_id records null and the literal 'missing'.

    Break caught: emitting ``"<corpus>:None"`` by stringifying before the
    None check.
    """
    result = {"section_id": None, "chunk_id": f"{CORPUS}:{HEX}"}
    row = ei.row(result, grain="section", corpus=CORPUS, rank=2)
    assert row["section_id"] is None
    assert row["identity_id"] == "missing"


def test_file_grain_is_source_path_verbatim():
    """source_path is the identity, unchanged -- prefix-free and not colon-checked.

    Break caught: composing ``f"{corpus}:{source_path}`` at file grain.
    """
    result = {"source_path": "a/b/c.md", "section_id": "x"}
    assert ei.identity_id(result, grain="file", corpus=CORPUS) == "a/b/c.md"
    assert ei.identity_id({"source_path": "C:/docs/a.md"}, grain="file", corpus=CORPUS) == "C:/docs/a.md"


def test_chunk_grain_missing_chunk_id_is_null_and_missing():
    """An absent chunk_id records null and 'missing'; no fallback to another field.

    Break caught: falling back to source_path when chunk_id is absent, which
    would fabricate an id from another grain's field.
    """
    result = {"source_path": "a/b/c.md", "section_id": "s"}
    row = ei.row(result, grain="chunk", corpus=CORPUS, rank=3)
    assert row["chunk_id"] is None
    assert row["identity_id"] == "missing"


def test_file_grain_missing_source_path_is_null_and_missing():
    """An absent source_path records null and 'missing'; no fallback to an id.

    Break caught: falling back to chunk_id or section_id when source_path is
    absent, which would fabricate a file identity out of another grain's field.
    This is the third grain of AC7 -- the chunk-grain and section-grain cases
    above cannot catch a source_path-only fallback.
    """
    result = {"chunk_id": f"{CORPUS}:{HEX}", "section_id": "s"}
    row = ei.row(result, grain="file", corpus=CORPUS, rank=4)
    assert row["source_path"] is None
    assert row["identity_id"] == "missing"


def test_missing_is_not_a_unique_identity():
    """Two different results with the grain field absent both record 'missing'.

    ``"missing"`` is an absence marker, not an identity: it is the literal the
    contract names (see Rule 2), and it carries no corpus, no rank and no hash,
    so two rows can and do share it. This is intended behaviour, pinned so a
    later reader cannot mistake it for a collision bug and "fix" it with a
    fabricated suffix -- Rule 2 forbids exactly that.

    Break caught: a sentinel made unique (suffix, prefix, rank, hash), which
    would change the naming table, or a test that asserts uniqueness and thus
    contradicts the contract.
    """
    section_a = ei.identity_id(
        {"section_id": None, "chunk_id": f"{CORPUS}:aaaa"}, grain="section", corpus=CORPUS
    )
    section_b = ei.identity_id(
        {"section_id": None, "chunk_id": f"{CORPUS}:bbbb"}, grain="section", corpus=CORPUS
    )
    assert section_a == section_b == "missing"
    file_a = ei.identity_id({"source_path": None}, grain="file", corpus=CORPUS)
    file_b = ei.identity_id({"source_path": None}, grain="file", corpus=CORPUS)
    assert file_a == file_b == "missing"
    # Two rows in one recorded query, at distinct ranks, carry the same id.
    rows = [
        ei.row({"section_id": None}, grain="section", corpus=CORPUS, rank=n)
        for n in (1, 2)
    ]
    assert [r["identity_id"] for r in rows] == ["missing", "missing"]
    assert [r["rank"] for r in rows] == [1, 2]


def test_module_documents_staleness():
    """The staleness statement is part of the module's contract.

    Break caught: deleting the paragraph that says a record is valid only
    within the index it was recorded against.
    """
    doc = inspect.getdoc(ei)
    assert doc is not None
    assert "index it was recorded against" in doc
