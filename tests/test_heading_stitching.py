"""Tests for heading line-wrap stitching in the PDF converter.

Oracle FCCS PDFs wrap long titles across 2+ physical lines.  pymupdf groups
the lines of a wrapped heading into a single block with multiple line
entries at the same heading font size.  The converter stitches these
into one logical heading before emitting markdown.

Tests cover:
1. Wrapped headings are stitched (regression test for truncation bug)
2. No over-stitching (heading does not absorb following body text)
3. Standalone headings remain standalone
4. Duplicate consecutive headings are still suppressed
5. Real fixture (test-doc.pdf) still converts correctly
"""

from __future__ import annotations

import re

import pytest

from guaipeca.converter import Converter

# Real Oracle FCCS calibration PDF (see docs/heading-validation.md).
# Tests that need the full document skip when it is absent.
_FCCS_PDF = "/tmp/guaipeca-calib/oracle-fccs.pdf"


@pytest.fixture
def converter():
    """Converter instance without cache (fresh conversion each test)."""
    return Converter()


@pytest.fixture
def wrapped_pdf(tmp_path):
    """Path to the synthetic wrapped-heading fixture."""
    return "tests/fixtures/wrapped-heading.pdf"


def _extract_headings(markdown: str) -> list[tuple[int, str]]:
    """Extract (level, text) pairs from markdown heading lines."""
    headings = []
    for line in markdown.split("\n"):
        m = re.match(r"^(#{1,6})\s+(.+)$", line)
        if m:
            headings.append((len(m.group(1)), m.group(2)))
    return headings


class TestHeadingStitching:
    """Test that wrapped headings (multi-line in one block) are stitched."""

    def test_wrapped_heading_is_stitched(self, converter, wrapped_pdf):
        """Two heading-sized lines in one block → one heading, not two."""
        md = converter._convert_pdf_with_headings(wrapped_pdf)
        headings = _extract_headings(md)

        # The wrapped heading must appear as a single complete heading
        stitched = [h for h in headings if "Configuring Detailed Analysis" in h[1]]
        assert len(stitched) == 1, f"Expected 1 stitched heading, got {stitched}"
        assert "Consolidation and Close" in stitched[0][1], (
            f"Heading should contain the continuation text: {stitched[0][1]}"
        )

    def test_no_truncated_headings(self, converter, wrapped_pdf):
        """No heading should end with a conjunction (truncation signal)."""
        md = converter._convert_pdf_with_headings(wrapped_pdf)
        headings = _extract_headings(md)

        conjunctions = {"and", "or", "of", "the", "for", "with", "in", "to", "on", "at", "by", "from"}
        truncated = [
            h for h in headings
            if h[1].split()[-1].lower().rstrip(",.;:") in conjunctions
        ]
        assert truncated == [], f"Found truncated headings: {truncated}"

    def test_no_stray_continuation_fragments(self, converter, wrapped_pdf):
        """No standalone 'Close' or 'Consolidation' fragments as headings."""
        md = converter._convert_pdf_with_headings(wrapped_pdf)
        headings = _extract_headings(md)

        stray_fragments = {"Close", "Consolidation", "Financial", "and"}
        stray = [h for h in headings if h[1] in stray_fragments]
        assert stray == [], f"Found stray continuation fragments: {stray}"


class TestNoOverStitching:
    """Test that headings are NOT merged with following body text."""

    def test_standalone_heading_not_merged_with_body(self, converter, wrapped_pdf):
        """A heading followed by body text must not absorb the body text."""
        md = converter._convert_pdf_with_headings(wrapped_pdf)
        headings = _extract_headings(md)

        # "Standalone Section" must be a heading by itself
        standalone = [h for h in headings if h[1] == "Standalone Section"]
        assert len(standalone) == 1, (
            f"Expected 'Standalone Section' as a standalone heading, got: {standalone}"
        )

        # The body paragraph must NOT be part of any heading
        body_in_heading = [h for h in headings if "Body paragraph" in h[1]]
        assert body_in_heading == [], (
            f"Body text was absorbed into a heading: {body_in_heading}"
        )

    def test_wrapped_heading_not_merged_with_following_body(self, converter, wrapped_pdf):
        """The stitched heading must not absorb body text from the next block."""
        md = converter._convert_pdf_with_headings(wrapped_pdf)
        headings = _extract_headings(md)

        # Find the stitched heading and verify it doesn't contain body text
        stitched = [h for h in headings if "Configuring Detailed Analysis" in h[1]]
        assert len(stitched) == 1
        # Must NOT contain body text from the following block
        assert "body text" not in stitched[0][1].lower(), (
            f"Stitched heading absorbed body text: {stitched[0][1]}"
        )
        assert "describes" not in stitched[0][1].lower(), (
            f"Stitched heading absorbed body text: {stitched[0][1]}"
        )


class TestExistingBehaviour:
    """Test that existing behaviour is not broken by the stitching fix."""

    def test_test_doc_pdf_converts_correctly(self, converter):
        """The real Oracle manual excerpt fixture still converts correctly."""
        md = converter._convert_pdf_with_headings("tests/fixtures/test-doc.pdf")
        headings = _extract_headings(md)

        # Should have the expected headings
        assert len(headings) >= 6, f"Expected at least 6 headings, got {len(headings)}"
        assert headings[0][1] == "Understanding RAG: Retrieval-Augmented Generation"

        # No truncated headings
        conjunctions = {"and", "or", "of", "the", "for", "with", "in", "to", "on", "at", "by", "from"}
        truncated = [
            h for h in headings
            if h[1].split()[-1].lower().rstrip(",.;:") in conjunctions
        ]
        assert truncated == [], f"Found truncated headings in test-doc.pdf: {truncated}"

    def test_main_title_heading_preserved(self, converter, wrapped_pdf):
        """The single-line H1 'Main Title' must remain as-is."""
        md = converter._convert_pdf_with_headings(wrapped_pdf)
        headings = _extract_headings(md)

        assert headings[0] == (1, "Main Title"), (
            f"First heading should be 'Main Title', got: {headings[0]}"
        )

    def test_duplicate_consecutive_headings_suppressed(self, converter, wrapped_pdf):
        """Duplicate consecutive headings are still suppressed."""
        # The fixture doesn't have duplicates, but we verify the suppression
        # logic still works by checking no heading appears twice consecutively
        md = converter._convert_pdf_with_headings(wrapped_pdf)
        headings = _extract_headings(md)

        for i in range(1, len(headings)):
            if headings[i] == headings[i - 1]:
                pytest.fail(f"Duplicate consecutive heading: {headings[i]}")

class TestChapterNumberTitleMerge:
    """Bare section labels (chapter numbers) must merge with their titles.

    Regression: Oracle FCCS typesets the chapter number and the chapter title
    as adjacent heading-sized lines in the SAME block but at DIFFERENT font
    sizes (e.g. 30pt number + 24pt title).  The old size-equality-only
    stitcher emitted "## 5" and "### Managing Security" as two headings.
    """

    def test_bare_label_regex_matches_structural_labels(self):
        from guaipeca.converter import _BARE_SECTION_LABEL

        for label in ["1", "5", "10", "30", "5.2", "5.10.3", "A.1", "Chapter 5", "Section 3.1"]:
            assert _BARE_SECTION_LABEL.match(label), f"should match: {label!r}"

    def test_bare_label_regex_rejects_prose_and_lone_letters(self):
        from guaipeca.converter import _BARE_SECTION_LABEL

        # Prose titles and a lone letter (e.g. an appendix "A" heading, which
        # is usually a real standalone heading) must NOT match.
        for prose in [
            "Managing Security",
            "Creating and Running an EPM Center of Excellence",
            "Overview of the Home Page",
            "1 Introduction",  # label + text on one line = already a title
            "A",
        ]:
            assert not _BARE_SECTION_LABEL.match(prose), f"should NOT match: {prose!r}"

    def test_chapter_number_and_title_merge(self, converter):
        """A bare number heading followed by a different-size title merges.

        Note: on the real FCCS PDF, double-digit chapter numbers (10+) are
        emitted by pymupdf as a SEPARATE block from the title, so this only
        asserts the single-digit chapters that share a block.
        """
        import os

        import pytest

        if not os.path.exists(_FCCS_PDF):
            pytest.skip("real FCCS calibration PDF not present")

        md = converter._convert_pdf_with_headings(_FCCS_PDF)
        headings = _extract_headings(md)

        # Body chapter headings (H1-H3) must carry their title, not be bare
        # numbers.  TOC page numbers (H5) are legitimately bare, so only
        # check levels 1-3.
        bare = [h for h in headings if h[1].strip().isdigit()]
        body_bare = [h for h in bare if h[0] <= 3]
        # Single-digit chapters (1-9) share a block with the title and must
        # merge.  Double-digit chapters are a separate-block case (see
        # test_chapter_number_cross_block) and are excluded here.
        single_digit_bare = [h for h in body_bare if len(h[1].strip()) == 1]
        assert single_digit_bare == [], (
            f"unmerged single-digit chapter numbers: {single_digit_bare}"
        )

        # And a known chapter must carry its name.
        ch5 = [h for h in headings if h[1].startswith("5 ") and "Managing Security" in h[1]]
        assert len(ch5) == 1, f"expected merged '5 Managing Security', got {ch5}"

    def test_chapter_number_cross_block(self, converter):
        """Double-digit chapters (separate block from title) must also merge.

        pymupdf splits the 30pt number and 24pt title into different blocks
        for chapters 10+; the stitcher must bridge that boundary in the same
        way it already does for TOC numbers.
        """
        import os

        import pytest

        if not os.path.exists(_FCCS_PDF):
            pytest.skip("real FCCS calibration PDF not present")

        md = converter._convert_pdf_with_headings(_FCCS_PDF)
        headings = _extract_headings(md)

        # Chapter 10's title must be attached to its number.
        ch10 = [h for h in headings if h[1].startswith("10 ") and "Integrating Cloud EPM" in h[1]]
        assert len(ch10) == 1, f"expected merged '10 Integrating Cloud EPM...', got {ch10}"

    def test_merged_chapter_keeps_label_level(self, converter):
        """A merged chapter label must keep the label's level, not the title's.

        Regression: the case-(b) merge used to adopt the title's font size as
        the heading size, so a 30pt chapter number + 24pt title emitted at the
        title's level (H3) instead of the chapter level (H2).  The chunker
        splits sections only on H2 headings, so demoting the chapter to H3
        collapsed the entire book into a single H2 section.  The merged
        heading must stay at the number's level.
        """
        import os

        import pytest

        if not os.path.exists(_FCCS_PDF):
            pytest.skip("real FCCS calibration PDF not present")

        md = converter._convert_pdf_with_headings(_FCCS_PDF)
        headings = _extract_headings(md)

        chapters = [h for h in headings if h[1].startswith("5 ") and "Managing Security" in h[1]]
        assert len(chapters) == 1, f"expected merged '5 Managing Security', got {chapters}"
        level = chapters[0][0]
        assert level == 2, (
            f"merged chapter number+title must keep the label's level (H2), got H{level}: "
            f"{chapters[0]!r}"
        )


class TestCrossBlockLabelMerge:
    """A bare label in one block must merge with the title in the next block.

    Regression: ``pending_label`` used to be declared inside the per-block
    loop, so it reset on every block and the cross-block merge branch was
    unreachable.  A "5" heading and its "Managing Security" title in separate
    blocks came out as two headings.
    """

    def _build_pdf(
        self, tmp_path, title_size: float, *, include_18pt_context: bool = False
    ) -> str:
        import pymupdf

        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_text((72, 80), "Main Title", fontsize=24)
        page.insert_text(
            (72, 120),
            "Body paragraph that establishes the body font size for detection "
            "in this synthetic document.",
            fontsize=11,
        )
        # Different y positions make pymupdf emit these as separate blocks.
        page.insert_text((72, 200), "5", fontsize=18)
        page.insert_text((72, 260), "Managing Security", fontsize=title_size)
        if include_18pt_context:
            # A one-character span is ignored when the body font is
            # established, so when the title is not 18pt we need another
            # 18pt heading to register that size in the histogram.
            page2 = doc.new_page()
            page2.insert_text((72, 80), "Appendix", fontsize=18)
            page2.insert_text((72, 120), "Details", fontsize=16)
            page2.insert_text(
                (72, 160),
                "Context body text for the second synthetic page of this document.",
                fontsize=11,
            )
        path = tmp_path / f"cross-block-{title_size}.pdf"
        doc.save(str(path))
        doc.close()
        return str(path)

    def _span_blocks(self, path: str) -> dict[str, tuple[int, int]]:
        import pymupdf

        found: dict[str, tuple[int, int]] = {}
        doc = pymupdf.open(path)
        for page_index, page in enumerate(doc):
            for block_index, block in enumerate(page.get_text("dict")["blocks"]):
                if block.get("type", 0) != 0:
                    continue
                for line in block.get("lines", []):
                    text = "".join(s["text"] for s in line["spans"]).strip()
                    if text in ("5", "6", "Managing Security", "Appendix"):
                        found[text] = (page_index, block_index)
        doc.close()
        return found

    def test_cross_block_same_size_merges(self, converter, tmp_path):
        """Same-size bare label and title in different blocks → one heading."""
        path = self._build_pdf(tmp_path, title_size=18)

        # Guard: the two lines must really be in different blocks, otherwise
        # this test could pass via the existing same-block stitching path.
        blocks = self._span_blocks(path)
        assert blocks["5"] != blocks["Managing Security"], blocks

        headings = _extract_headings(converter._convert_pdf_with_headings(path))

        merged = [h for h in headings if "5 Managing Security" in h[1]]
        assert len(merged) == 1, f"expected one merged heading, got {headings}"
        bare = [h for h in headings if h[1].strip() == "5"]
        assert bare == [], f"standalone '5' heading still present: {headings}"

    def test_cross_block_different_size_merges(self, converter, tmp_path):
        """A differently-sized title is still the label's continuation.

        Oracle FCCS chapters 10+ put the 30pt chapter number and the 24pt
        title in separate blocks.  The cross-block merge must mirror the
        same-block case-(b) path: keep the label's size for the heading level
        and adopt the title's size for subsequent wrapped lines.
        """
        path = self._build_pdf(
            tmp_path, title_size=16, include_18pt_context=True
        )

        blocks = self._span_blocks(path)
        assert blocks["5"] != blocks["Managing Security"], blocks

        headings = _extract_headings(converter._convert_pdf_with_headings(path))

        merged = [h for h in headings if "5 Managing Security" in h[1]]
        assert len(merged) == 1, f"expected one merged heading, got {headings}"
        assert merged[0][0] == 2, (
            f"merged chapter must keep the label's level (H2), got {merged[0]!r}"
        )
        assert not any(h[1].strip() == "5" for h in headings), headings
        # The context heading from the next page stays separate.
        assert any(h[1] == "Appendix" for h in headings), headings

    def test_larger_title_is_not_merged(self, converter, tmp_path):
        """A heading larger than the held label is a new heading, not its title.

        Regression: the cycle-2 merge accepted any following heading, so a
        page footer or an unrelated larger heading could bind to the label.
        """
        path = self._build_pdf(
            tmp_path, title_size=24, include_18pt_context=True
        )

        blocks = self._span_blocks(path)
        assert blocks["5"] != blocks["Managing Security"], blocks

        headings = _extract_headings(converter._convert_pdf_with_headings(path))

        assert any(h[1].strip() == "5" for h in headings), headings
        assert any(h[1] == "Managing Security" for h in headings), headings
        assert not any("5 Managing Security" in h[1] for h in headings), headings

    def test_cross_page_label_does_not_merge(self, converter, tmp_path):
        """A label at the end of a page does not bind to the next page's heading.

        Regression: ``pending_label`` survived the page break, so a heading
        sized footer or page number merged into the next chapter title.
        """
        import pymupdf

        path = tmp_path / "cross-page-label.pdf"
        doc = pymupdf.open()
        page1 = doc.new_page()
        page1.insert_text((72, 80), "Main Title", fontsize=24)
        page1.insert_text(
            (72, 120),
            "Body paragraph that establishes the body font size for detection.",
            fontsize=11,
        )
        page1.insert_text((72, 200), "5", fontsize=18)
        page2 = doc.new_page()
        page2.insert_text((72, 80), "Appendix", fontsize=18)
        page2.insert_text(
            (72, 120),
            "Body text for the second page of this synthetic document.",
            fontsize=11,
        )
        doc.save(str(path))
        doc.close()

        blocks = self._span_blocks(str(path))
        assert blocks["5"][0] != blocks["Appendix"][0], blocks

        headings = _extract_headings(converter._convert_pdf_with_headings(str(path)))

        assert any(h[1].strip() == "5" for h in headings), headings
        assert any(h[1] == "Appendix" for h in headings), headings
        assert not any("5 Appendix" in h[1] for h in headings), headings

    def test_single_character_label_size_is_in_the_histogram(self, converter, tmp_path):
        """A one-character label registers its font size even if nothing else uses it.

        Regression: the font histogram skipped spans shorter than
        ``_HEADING_MIN_TEXT_LEN``, so a 30pt "5" whose size appeared nowhere
        else was dropped from ``size_to_level`` and read as body text.
        """
        import pymupdf

        path = tmp_path / "single-char-label-30pt.pdf"
        doc = pymupdf.open()
        page1 = doc.new_page()
        page1.insert_text(
            (72, 80),
            "Body paragraph that establishes the body font size for detection.",
            fontsize=11,
        )
        page1.insert_text((72, 160), "5", fontsize=30)
        page1.insert_text((72, 220), "Managing Security", fontsize=24)
        page2 = doc.new_page()
        page2.insert_text((72, 80), "Appendix", fontsize=24)
        page2.insert_text(
            (72, 120),
            "Body text for the second page of this synthetic document.",
            fontsize=11,
        )
        doc.save(str(path))
        doc.close()

        blocks = self._span_blocks(str(path))
        assert blocks["5"] != blocks["Managing Security"], blocks

        headings = _extract_headings(converter._convert_pdf_with_headings(str(path)))

        merged = [h for h in headings if h[1] == "5 Managing Security"]
        assert len(merged) == 1, f"expected one merged heading, got {headings}"
        assert not any(h[1].strip() == "5" for h in headings), headings

    def test_cross_block_consecutive_bare_labels_do_not_merge(self, converter, tmp_path):
        """Two bare labels in separate blocks are separate headings.

        Oracle TOC rows place chapter numbers in their own blocks.  Merging
        them produces a bogus "5 6" heading and collapses both sections, so
        the held label must be emitted standalone when the next line is also
        a bare label.
        """
        import pymupdf

        path = tmp_path / "cross-block-bare-labels.pdf"
        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_text((72, 80), "Main Title", fontsize=24)
        page.insert_text(
            (72, 120),
            "Body paragraph that establishes the body font size for detection.",
            fontsize=11,
        )
        # Register 18pt in the histogram without creating an adjacent label.
        page.insert_text((72, 170), "Appendix", fontsize=18)
        page.insert_text((72, 210), "Body text after the appendix heading.", fontsize=11)
        # The two labels are in separate blocks and directly adjacent.
        page.insert_text((72, 260), "5", fontsize=18)
        page.insert_text((72, 320), "6", fontsize=18)
        page.insert_text((72, 370), "Body text after the labels.", fontsize=11)
        doc.save(str(path))
        doc.close()

        blocks = self._span_blocks(str(path))
        assert blocks["5"] != blocks["6"], blocks

        headings = _extract_headings(converter._convert_pdf_with_headings(str(path)))

        assert (2, "5") in headings, headings
        assert (2, "6") in headings, headings
        assert not any("5 6" in h[1] for h in headings), headings

    def test_same_block_label_title_is_not_held_for_next_heading(
        self, converter, tmp_path
    ):
        """A complete same-block label+title must not absorb the next heading.

        Regression: appending the title in the same-size case (a) left
        ``heading_is_label`` set, so end-of-block held the complete
        "5 Managing Security" heading and the next same-size "Appendix"
        merged into it.
        """
        import pymupdf

        path = tmp_path / "same-block-label-title.pdf"
        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_text((72, 80), "Main Title", fontsize=24)
        page.insert_text(
            (72, 120),
            "Body paragraph that establishes the body font size for detection.",
            fontsize=11,
        )
        # Same block (close y positions), same 18pt size.
        page.insert_text((72, 200), "5", fontsize=18)
        page.insert_text((72, 218), "Managing Security", fontsize=18)
        # Next block, same size: must stay a separate heading.
        page.insert_text((72, 280), "Appendix", fontsize=18)
        page.insert_text((72, 320), "Details", fontsize=16)
        page.insert_text((72, 360), "Body text after the headings.", fontsize=11)
        doc.save(str(path))
        doc.close()

        blocks = self._span_blocks(str(path))
        assert blocks["5"] == blocks["Managing Security"], blocks

        headings = _extract_headings(converter._convert_pdf_with_headings(str(path)))

        assert (2, "5 Managing Security") in headings, headings
        assert (2, "Appendix") in headings, headings
        assert not any("Appendix" in h[1] and "Managing Security" in h[1] for h in headings), (
            headings
        )


class TestPageNumberHeadings:
    """Heading-sized page numbers must not become headings.

    Regression: the one-character histogram exception admitted any bare digit
    at any position, so a footer page number at 15pt registered as a heading
    size and a 5-page PDF emitted ``## 1`` through ``## 5`` as section
    boundaries.  The extra level also tripped size-clustering validation.
    """

    def test_footer_page_numbers_are_not_headings(self, converter, tmp_path):
        import pymupdf

        path = tmp_path / "page-numbers.pdf"
        doc = pymupdf.open()
        for number in range(1, 6):
            page = doc.new_page()
            height = page.rect.height
            if number == 1:
                page.insert_text((72, 80), "Main Title", fontsize=24)
                page.insert_text((72, 130), "Section One", fontsize=14)
            page.insert_text(
                (72, 200),
                "Body paragraph that establishes the body font size for this "
                "synthetic document." * 2,
                fontsize=11,
            )
            # Heading-sized page number in the footer margin.
            page.insert_text((300, height - 30), str(number), fontsize=15)
        doc.save(str(path))
        doc.close()

        headings = _extract_headings(converter._convert_pdf_with_headings(str(path)))

        page_numbers = [h for h in headings if h[1].strip().isdigit()]
        assert page_numbers == [], (
            f"page numbers were promoted to headings: {page_numbers}"
        )
        assert (1, "Main Title") in headings, headings
        assert (2, "Section One") in headings, headings

    @staticmethod
    def _build(path, pages: int, footer_size: float):
        import pymupdf

        doc = pymupdf.open()
        for number in range(1, pages + 1):
            page = doc.new_page()
            height = page.rect.height
            if number == 1:
                page.insert_text((72, 80), "Main Title", fontsize=24)
                page.insert_text((72, 130), "Section One", fontsize=18)
            page.insert_text(
                (72, 200),
                "Body paragraph that establishes the body font size for this "
                "synthetic document." * 2,
                fontsize=11,
            )
            page.insert_text((300, height - 30), str(number), fontsize=footer_size)
        doc.save(str(path))
        doc.close()

    def test_multi_digit_footer_page_numbers_are_not_headings(
        self, converter, tmp_path
    ):
        """A 12-page document must not emit "## 10", "## 11", "## 12".

        Regression: only spans shorter than two characters were margin-
        filtered, so the two-digit page numbers 10-12 admitted the 15pt
        footer into the histogram and every page number became a heading.
        """
        path = tmp_path / "page-numbers-12.pdf"
        self._build(path, pages=12, footer_size=15)

        headings = _extract_headings(converter._convert_pdf_with_headings(str(path)))

        page_numbers = [h for h in headings if h[1].strip().isdigit()]
        assert page_numbers == [], (
            f"page numbers were promoted to headings: {page_numbers}"
        )
        assert (1, "Main Title") in headings, headings
        assert (2, "Section One") in headings, headings

    def test_footer_page_number_at_heading_size_is_not_a_heading(
        self, converter, tmp_path
    ):
        """A footer page number is body text even at a real heading's size.

        Regression: the margin predicate ran only in the phase-1 histogram.
        Phase 2 accepted any line whose size was a heading size, so footers
        set to the section heading size emitted "## 1" through "## 12".
        """
        path = tmp_path / "page-numbers-heading-size.pdf"
        self._build(path, pages=12, footer_size=18)

        headings = _extract_headings(converter._convert_pdf_with_headings(str(path)))

        page_numbers = [h for h in headings if h[1].strip().isdigit()]
        assert page_numbers == [], (
            f"page numbers were promoted to headings: {page_numbers}"
        )
        assert (1, "Main Title") in headings, headings
        assert (2, "Section One") in headings, headings


class TestNumberedListMarkers:
    """One-character numbered-list markers must stay body text.

    Regression: the one-character histogram exception admitted any bare
    digit from the text body, so list markers "1".."5" set at 16pt next to
    11pt list text registered 16pt as a heading size and were emitted as
    "### 1" through "### 5".
    """

    def test_heading_sized_list_markers_stay_body_text(self, converter, tmp_path):
        import pymupdf

        path = tmp_path / "numbered-list-markers.pdf"
        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_text((72, 80), "Main Title", fontsize=24)
        page.insert_text((72, 130), "Section One", fontsize=18)
        page.insert_text(
            (72, 170),
            "Body paragraph that establishes the body font size for detection.",
            fontsize=11,
        )
        for i in range(1, 6):
            y = 220 + (i - 1) * 40
            page.insert_text((72, y), str(i), fontsize=16)
            page.insert_text((92, y), f"List item number {i} in the body.", fontsize=11)
        doc.save(str(path))
        doc.close()

        md = converter._convert_pdf_with_headings(str(path))
        headings = _extract_headings(md)

        markers = [h for h in headings if h[1].strip().isdigit()]
        assert markers == [], f"list markers were promoted to headings: {markers}"
        assert (1, "Main Title") in headings, headings
        assert (2, "Section One") in headings, headings
        # The markers survive as body lines, not as section boundaries.
        body_lines = {line.strip() for line in md.split("\n")}
        for i in range(1, 6):
            assert str(i) in body_lines, (i, body_lines)
            assert f"List item number {i} in the body." in body_lines, body_lines


class TestHyphenLineBreak:
    """A title wrapped at a hyphen must be rejoined into a single heading."""

    def test_join_hyphenated_helper(self):
        from guaipeca.converter import _join_hyphenated

        # Wrapped hyphenated words are rejoined...
        assert _join_hyphenated("Decision- Making") == "Decision-Making"
        assert _join_hyphenated("Server- Side Groovy") == "Server-Side Groovy"
        # ...but an intentional spaced hyphen is preserved.
        assert _join_hyphenated("Consolidation - Close") == "Consolidation - Close"
        assert _join_hyphenated("End of sentence - Start") == "End of sentence - Start"

    def test_wrapped_hyphen_heading_is_single(self, converter):
        """A heading broken as 'Decision-\\nMaking' is emitted as one heading."""
        import os

        import pytest

        if not os.path.exists(_FCCS_PDF):
            pytest.skip("real FCCS calibration PDF not present")

        md = converter._convert_pdf_with_headings(_FCCS_PDF)
        headings = _extract_headings(md)

        joined = [h for h in headings if "Decision-Making" in h[1]]
        assert joined, "expected a rejoined 'Decision-Making' heading"
        # No split variant must remain.
        split = [h for h in headings if "Decision- Making" in h[1] or h[1].endswith("Decision-")]
        assert split == [], f"split hyphen heading still present: {split}"


class TestBodyLineHashEscape:
    """Literal '#' body lines (code/ASCII) must not become headings.

    Oracle scripting guides embed shell/SQL comments such as '# befExport.py'
    or ASClI table rows starting with '#'.  Emitted verbatim they become ATX
    headings and the chunker mistakes them for real section boundaries.
    """

    def test_escape_helper(self):
        from guaipeca.converter import _escape_heading_marks

        assert _escape_heading_marks("# befExport.py") == r"\# befExport.py"
        assert _escape_heading_marks("## section") == r"\## section"
        assert _escape_heading_marks("###### deep") == r"\###### deep"
        # Mid-line hashes and non-heading '#' runs are untouched.
        assert _escape_heading_marks("mid # hash stays") == "mid # hash stays"
        assert _escape_heading_marks("#hashtag") == "#hashtag"

    def test_bracket_hash_body_line_is_not_a_heading(self, converter, tmp_path):
        """A body line beginning with '# ' must not be emitted as a heading."""
        import pymupdf

        doc = pymupdf.open()
        page1 = doc.new_page()
        page1.insert_text((72, 80), "Main Title", fontsize=24)
        page1.insert_text((72, 120), "Section One", fontsize=18)
        page2 = doc.new_page()
        page2.insert_text((72, 80), "Body paragraph describing the tool.", fontsize=11)
        page2.insert_text((72, 100), "# befExport.py", fontsize=11)
        page2.insert_text((72, 120), "More body text follows.", fontsize=11)
        pdf = tmp_path / "hash-body.pdf"
        doc.save(str(pdf))
        doc.close()

        md = converter._convert_pdf_with_headings(str(pdf))
        headings = _extract_headings(md)

        # The comment line must NOT appear as a heading...
        assert not any("befExport" in text for _, text in headings), (
            f"'# befExport.py' was promoted to a heading: {headings}"
        )
        # ...but is preserved in the body, escaped.
        assert r"\# befExport.py" in md, md
        # Sanity: the real headings survive.
        assert (1, "Main Title") in headings
        assert (2, "Section One") in headings


class TestWrappedHeadingWithBareTail:
    """A wrapped heading whose tail looks like a label is still one heading."""

    def test_same_block_wrapped_heading_with_bare_tail_is_stitched(
        self, converter, tmp_path
    ):
        """Regression: the label-on-label guard split "Chapter" + "5".

        The guard exists so two *bare labels* (TOC chapter numbers) do not
        stitch. It must not fire when the accumulator is an ordinary heading
        and only the continuation happens to match the bare-label regex.
        """
        import pymupdf

        path = tmp_path / "wrapped-heading-bare-tail.pdf"
        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_text((72, 80), "Main Title", fontsize=24)
        page.insert_text(
            (72, 120),
            "Body paragraph that establishes the body font size for detection.",
            fontsize=11,
        )
        # Same block: two physical lines of ONE 18pt wrapped heading.
        page.insert_text((72, 200), "Chapter", fontsize=18)
        page.insert_text((72, 218), "5", fontsize=18)
        page.insert_text((72, 260), "Body text after the heading.", fontsize=11)
        doc.save(str(path))
        doc.close()

        # Guard: this must exercise the same-block path, not the cross-block one.
        doc = pymupdf.open(str(path))
        in_one_block = False
        for block in doc[0].get_text("dict")["blocks"]:
            if block.get("type", 0) != 0:
                continue
            texts = [
                "".join(s["text"] for s in line["spans"]).strip()
                for line in block.get("lines", [])
            ]
            if "Chapter" in texts and "5" in texts:
                in_one_block = True
        doc.close()
        assert in_one_block, "fixture did not put 'Chapter' and '5' in one block"

        headings = _extract_headings(converter._convert_pdf_with_headings(str(path)))

        assert (2, "Chapter 5") in headings, headings
        assert not any(text == "5" for _, text in headings), headings
