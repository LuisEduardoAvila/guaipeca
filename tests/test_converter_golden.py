"""Golden-output tests for the PDF heading pipeline (#217).

Every expected string in ``tests/fixtures/golden`` was recorded from commit
610726c136982f08adafecd200717c6021ed280b by calling
``Converter()._convert_pdf_with_headings`` on the corresponding fixture.  The
refactor that split the pipeline into phases must not change a byte.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pymupdf
import pytest

from guaipeca.chunking import chunk_file
from guaipeca.converter import (
    _CONVERTER_CACHE_MARKER,
    Converter,
    _build_pdf_heading_profile,
    _stitch_pdf_headings,
    _validate_heading_tree,
)

FIXTURES = Path("tests/fixtures")
GOLDEN = FIXTURES / "golden"


@pytest.mark.parametrize(
    ("fixture", "golden"),
    [
        ("test-doc.pdf", "test-doc.headings.md"),
        ("wrapped-heading.pdf", "wrapped-heading.headings.md"),
    ],
)
def test_pdf_heading_output_matches_golden(fixture, golden):
    expected = (GOLDEN / golden).read_text(encoding="utf-8")
    actual = Converter()._convert_pdf_with_headings(str(FIXTURES / fixture))
    assert actual == expected


def test_convert_and_chunking_match_baseline():
    source = "tests/fixtures/test-doc.pdf"
    expected = (GOLDEN / "test-doc.headings.md").read_text(encoding="utf-8")

    assert Converter().convert(source) == expected

    chunks = chunk_file(source, expected)
    assert [(chunk.heading_path, chunk.section_id) for chunk in chunks] == [
        (["Understanding RAG: Retrieval-Augmented Generation"], "6e760f77a432d43e"),
        (
            [
                "Understanding RAG: Retrieval-Augmented Generation",
                "1. Introduction to RAG",
            ],
            "9a122fcb92643cf7",
        ),
        (
            [
                "Understanding RAG: Retrieval-Augmented Generation",
                "2. How RAG Works",
            ],
            "e85447812b3ef9c6",
        ),
        (
            [
                "Understanding RAG: Retrieval-Augmented Generation",
                "3. Architecture Components",
            ],
            "73bbd5b253b528af",
        ),
        (
            [
                "Understanding RAG: Retrieval-Augmented Generation",
                "4. Comparison of RAG Approaches",
            ],
            "8272f638cd5ce6eb",
        ),
        (
            [
                "Understanding RAG: Retrieval-Augmented Generation",
                "5. Best Practices",
            ],
            "90e54ad426954371",
        ),
        (
            [
                "Understanding RAG: Retrieval-Augmented Generation",
                "6. Conclusion",
            ],
            "0d7e663c39217e38",
        ),
    ]


def test_phases_are_separately_callable():
    source = str(FIXTURES / "test-doc.pdf")
    expected = (GOLDEN / "test-doc.headings.md").read_text(encoding="utf-8")

    doc = pymupdf.open(source)
    try:
        profile = _build_pdf_heading_profile(doc)
        assert profile.body_size == 11.0
        assert profile.heading_sizes == (24.0, 16.0)
        assert profile.size_to_level == {24.0: 1, 16.0: 2}

        output_lines, emitted_headings = _stitch_pdf_headings(doc, profile.size_to_level)
    finally:
        doc.close()

    assert _validate_heading_tree(emitted_headings, profile.size_to_level) == (True, [])
    assert "\n".join(output_lines) == expected


@pytest.mark.parametrize(
    ("fixture", "golden", "reason_fragments"),
    [
        (
            "oracle-template-sim.pdf",
            "oracle-template-sim.markitdown.md",
            ("collapse ratio 1.00 > 0.5",),
        ),
        (
            "oracle-manual-sim.pdf",
            "oracle-manual-sim.markitdown.md",
            ("size clustering", "first heading is H6"),
        ),
    ],
)
def test_invalid_heading_tree_falls_back_to_markitdown(
    fixture, golden, reason_fragments, caplog
):
    source = f"tests/fixtures/{fixture}"
    expected = (GOLDEN / golden).read_text(encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="guaipeca.converter"):
        actual = Converter()._convert_pdf_with_headings(source)

    assert actual == expected
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING
        and "Heading tree validation failed" in record.getMessage()
    ]
    assert len(warnings) == 1
    warning = warnings[0]
    assert warning.startswith(f"Heading tree validation failed for {source}: ")
    assert warning.endswith(". Falling back to markitdown.")
    for fragment in reason_fragments:
        assert fragment in warning


def test_converter_cache_marker_unchanged():
    assert _CONVERTER_CACHE_MARKER == "converter-cache-v4"


class _FakeMarkitdown:
    def __init__(self, text):
        self.text = text
        self.calls = []

    def convert(self, file_path):
        self.calls.append(file_path)
        return type("Result", (), {"text_content": self.text})()


def _converter_with_fake_markitdown(text="fallback"):
    converter = Converter()
    fake = _FakeMarkitdown(text)
    converter._markitdown = fake
    return converter, fake


def test_no_text_falls_back_to_markitdown(tmp_path, caplog):
    source = tmp_path / "blank.pdf"
    doc = pymupdf.open()
    doc.new_page()
    doc.save(str(source))
    doc.close()

    converter, fake = _converter_with_fake_markitdown()
    with caplog.at_level(logging.INFO, logger="guaipeca.converter"):
        result = converter._convert_pdf_with_headings(str(source))

    assert result == "fallback"
    assert fake.calls == [str(source)]
    assert (
        f"pymupdf extracted no text from {source}, falling back to markitdown"
        in caplog.text
    )


def test_uniform_font_falls_back_to_markitdown(tmp_path, caplog):
    source = tmp_path / "uniform.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text(
        (72, 80),
        "Body text at a single font size establishes a uniform document.",
        fontsize=11,
    )
    doc.save(str(source))
    doc.close()

    converter, fake = _converter_with_fake_markitdown()
    with caplog.at_level(logging.INFO, logger="guaipeca.converter"):
        result = converter._convert_pdf_with_headings(str(source))

    assert result == "fallback"
    assert fake.calls == [str(source)]
    assert (
        f"No heading sizes detected in {source} "
        "(body=11.0pt, all text similar size), using markitdown"
    ) in caplog.text
