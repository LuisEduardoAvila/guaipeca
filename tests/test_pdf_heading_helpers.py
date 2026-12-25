"""Direct tests for the six helpers the PDF phase split created (#233, F4).

``_convert_pdf_with_headings`` was split into three phase functions plus the
helpers below.  Until this module existed the helpers were exercised only
end-to-end through a document conversion, so a wrong edit to one branch of the
stitching rules failed a fixture rather than naming a rule.  Every test here
calls a helper directly with an accumulator, a line and a size that the test
constructs, and asserts on the helper's return value or on the state it leaves
behind.  No test opens a PDF and none reads ``tests/fixtures/golden/``.

Helpers covered:
1. ``_start_pdf_heading``      — seeding the accumulator
2. ``_emit_pending_label``     — emitting a held label
3. ``_apply_pending_label``    — label/title merge decisions
4. ``_flush_pdf_heading``      — emit-and-reset, and the hold-label branch
5. ``_append_pdf_heading_line``— the in-block merge cases
6. ``_stitch_pdf_block``       — the block driver
"""

from __future__ import annotations

from guaipeca.converter import (
    _append_pdf_heading_line,
    _apply_pending_label,
    _emit_pending_label,
    _flush_pdf_heading,
    _PdfHeadingAccumulator,
    _start_pdf_heading,
    _stitch_pdf_block,
)

# Two heading sizes as phase 1 would map them: 30pt → H1, 24pt → H2.
SIZE_TO_LEVEL = {30.0: 1, 24.0: 2}


def _acc() -> _PdfHeadingAccumulator:
    return _PdfHeadingAccumulator()


def _scratch() -> tuple[list[str], list[tuple[int, str, float]], list[str | None]]:
    """Fresh output buffers, as ``_stitch_pdf_block`` builds them per block."""
    return [], [], [None]


# ---------------------------------------------------------------------------
# 1. _start_pdf_heading
# ---------------------------------------------------------------------------

def test_start_pdf_heading_defaults_level_size_to_size():
    acc = _acc()
    _start_pdf_heading(acc, ["Chapter"], 24.0, is_label=False)

    assert acc.parts == ["Chapter"]
    assert acc.size == 24.0
    # No explicit level_size: it must default to the line's own size.
    assert acc.level_size == 24.0
    assert acc.is_label is False


def test_start_pdf_heading_keeps_explicit_level_size():
    acc = _acc()
    _start_pdf_heading(acc, ["5", "Title"], 24.0, level_size=30.0, is_label=False)

    assert acc.parts == ["5", "Title"]
    assert acc.size == 24.0
    # The label's size governs the level even though the running size is the
    # title's.
    assert acc.level_size == 30.0
    assert acc.is_label is False


def test_start_pdf_heading_resets_a_used_accumulator():
    acc = _acc()
    _start_pdf_heading(acc, ["Old", "Heading"], 30.0, level_size=30.0, is_label=True)
    _start_pdf_heading(acc, ["New"], 24.0, is_label=False)

    # Every field is overwritten, not only the ones the new call mentions.
    assert acc.parts == ["New"]
    assert acc.size == 24.0
    assert acc.level_size == 24.0
    assert acc.is_label is False


# ---------------------------------------------------------------------------
# 2. _emit_pending_label
# ---------------------------------------------------------------------------

def test_emit_pending_label_emits_markdown_heading():
    output_lines, emitted, last_marker = _scratch()
    _emit_pending_label((1, "Chapter 5", 30.0), SIZE_TO_LEVEL, output_lines, emitted, last_marker)

    assert output_lines == ["# Chapter 5", ""]
    assert emitted == [(1, "Chapter 5", 30.0)]
    assert last_marker == ["# Chapter 5"]


def test_emit_pending_label_uses_the_stored_size_not_the_text():
    # The label's size in the tuple decides the level: 24.0 maps to H2 even
    # though the same text could be given at 30.0.
    output_lines, emitted, last_marker = _scratch()
    _emit_pending_label((2, "Chapter 5", 24.0), SIZE_TO_LEVEL, output_lines, emitted, last_marker)

    assert output_lines == ["## Chapter 5", ""]
    assert emitted == [(2, "Chapter 5", 24.0)]


def test_emit_pending_label_suppresses_duplicate_of_last_marker():
    output_lines, emitted, last_marker = _scratch()
    _emit_pending_label((1, "Chapter 5", 30.0), SIZE_TO_LEVEL, output_lines, emitted, last_marker)
    _emit_pending_label((1, "Chapter 5", 30.0), SIZE_TO_LEVEL, output_lines, emitted, last_marker)

    assert output_lines == ["# Chapter 5", ""]
    assert emitted == [(1, "Chapter 5", 30.0)]


# ---------------------------------------------------------------------------
# 3. _apply_pending_label
# ---------------------------------------------------------------------------

def test_apply_pending_label_merges_title_into_labels_level():
    """The case-(b) invariant, pinned where it is set.

    A bare label at 30pt followed by a title at 24pt must seed the combined
    heading with the *label's* size as ``level_size``.  Flushing must then
    emit the chapter at the label's level (H1), not the title's (H2).
    """
    acc = _acc()
    pending = (1, "5", 30.0)
    output_lines, emitted, last_marker = _scratch()

    _apply_pending_label(
        acc, pending, "The Chapter Title", 24.0, False,
        SIZE_TO_LEVEL, output_lines, emitted, last_marker,
    )

    assert acc.parts == ["5", "The Chapter Title"]
    assert acc.size == 24.0
    assert acc.level_size == 30.0
    assert acc.is_label is False

    returned = _flush_pdf_heading(acc, pending, SIZE_TO_LEVEL, output_lines, emitted, last_marker)
    assert returned == pending
    # Level 1, the label's, even though the last line seen was 24pt → H2.
    assert emitted == [(1, "5 The Chapter Title", 30.0)]
    assert output_lines == ["# 5 The Chapter Title", ""]


def test_apply_pending_label_does_not_merge_larger_title():
    # A title *larger* than the label is not its continuation.
    acc = _acc()
    pending = (2, "5", 24.0)
    output_lines, emitted, last_marker = _scratch()

    _apply_pending_label(
        acc, pending, "A Bigger Title", 30.0, False,
        SIZE_TO_LEVEL, output_lines, emitted, last_marker,
    )

    # The label was emitted on its own...
    assert emitted == [(2, "5", 24.0)]
    assert output_lines == ["## 5", ""]
    # ...and the title started a fresh accumulator.
    assert acc.parts == ["A Bigger Title"]
    assert acc.size == 30.0
    assert acc.level_size == 30.0
    assert acc.is_label is False


def test_apply_pending_label_does_not_merge_title_below_gap():
    # A title more than _MAX_LABEL_TITLE_GAP (6pt) below the label is a
    # different heading, not a continuation.
    acc = _acc()
    pending = (1, "5", 30.0)
    output_lines, emitted, last_marker = _scratch()

    _apply_pending_label(
        acc, pending, "Unrelated Heading", 20.0, False,
        SIZE_TO_LEVEL, output_lines, emitted, last_marker,
    )

    assert emitted == [(1, "5", 30.0)]
    assert acc.parts == ["Unrelated Heading"]
    assert acc.size == 20.0


def test_apply_pending_label_never_stitches_two_bare_labels():
    # Two bare labels in a row are separate headings (e.g. a TOC).
    acc = _acc()
    pending = (1, "5", 30.0)
    output_lines, emitted, last_marker = _scratch()

    _apply_pending_label(
        acc, pending, "6", 30.0, True,
        SIZE_TO_LEVEL, output_lines, emitted, last_marker,
    )

    assert emitted == [(1, "5", 30.0)]
    assert acc.parts == ["6"]
    assert acc.is_label is True


# ---------------------------------------------------------------------------
# 4. _flush_pdf_heading
# ---------------------------------------------------------------------------

def test_flush_pdf_heading_emits_and_resets():
    acc = _acc()
    _start_pdf_heading(acc, ["Understanding", "RAG"], 24.0, level_size=30.0, is_label=False)
    output_lines, emitted, last_marker = _scratch()

    returned = _flush_pdf_heading(acc, None, SIZE_TO_LEVEL, output_lines, emitted, last_marker)

    assert returned is None
    # The level comes from level_size (30.0 → H1), not from size (24.0).
    assert emitted == [(1, "Understanding RAG", 30.0)]
    assert output_lines == ["# Understanding RAG", ""]
    # In-place reset: every field cleared.
    assert acc.parts == []
    assert acc.size is None
    assert acc.level_size is None
    assert acc.is_label is False


def test_flush_pdf_heading_holds_bare_label_when_asked():
    """The held-label branch: return value *and* reset, not produced text.

    A single-part bare label flushed with ``hold_label=True`` must come back
    as the new ``pending_label`` (level, text, size) and must leave the
    accumulator reset, so the next block can merge its title.
    """
    acc = _acc()
    _start_pdf_heading(acc, ["5"], 30.0, is_label=True)
    output_lines, emitted, last_marker = _scratch()

    returned = _flush_pdf_heading(
        acc, None, SIZE_TO_LEVEL, output_lines, emitted, last_marker, hold_label=True
    )

    assert returned == (1, "5", 30.0)
    # Held, not emitted: the block produced no heading here.
    assert emitted == []
    assert output_lines == []
    assert acc.parts == []
    assert acc.size is None
    assert acc.level_size is None
    assert acc.is_label is False


def test_flush_pdf_heading_emits_bare_label_without_hold():
    # Same accumulator without hold_label: the label is emitted, not held.
    acc = _acc()
    _start_pdf_heading(acc, ["5"], 30.0, is_label=True)
    output_lines, emitted, last_marker = _scratch()

    returned = _flush_pdf_heading(acc, None, SIZE_TO_LEVEL, output_lines, emitted, last_marker)

    assert returned is None
    assert emitted == [(1, "5", 30.0)]
    assert output_lines == ["# 5", ""]


def test_flush_pdf_heading_does_not_hold_when_label_already_pending():
    # Only one label may be held: with one already pending, this one is
    # emitted instead of overwriting it.
    acc = _acc()
    _start_pdf_heading(acc, ["6"], 30.0, is_label=True)
    pending = (1, "5", 30.0)
    output_lines, emitted, last_marker = _scratch()

    returned = _flush_pdf_heading(
        acc, pending, SIZE_TO_LEVEL, output_lines, emitted, last_marker, hold_label=True
    )

    assert returned == pending
    assert emitted == [(1, "6", 30.0)]
    assert output_lines == ["# 6", ""]


def test_flush_pdf_heading_is_a_noop_on_empty_accumulator():
    acc = _acc()
    output_lines, emitted, last_marker = _scratch()

    returned = _flush_pdf_heading(
        acc, None, SIZE_TO_LEVEL, output_lines, emitted, last_marker, hold_label=True
    )

    assert returned is None
    assert emitted == []
    assert output_lines == []


# ---------------------------------------------------------------------------
# 5. _append_pdf_heading_line
# ---------------------------------------------------------------------------

def test_append_pdf_heading_line_starts_first_heading():
    acc = _acc()
    output_lines, emitted, last_marker = _scratch()

    returned = _append_pdf_heading_line(
        acc, None, "Introduction", 24.0, False,
        SIZE_TO_LEVEL, output_lines, emitted, last_marker,
    )

    assert returned is None
    assert acc.parts == ["Introduction"]
    assert acc.size == 24.0
    assert acc.level_size == 24.0
    assert acc.is_label is False
    assert emitted == []


def test_append_pdf_heading_line_accumulates_wrapped_title():
    """Case (a): a same-size continuation is stitched into one heading."""
    acc = _acc()
    _start_pdf_heading(acc, ["Understanding"], 24.0, is_label=False)
    output_lines, emitted, last_marker = _scratch()

    returned = _append_pdf_heading_line(
        acc, None, "RAG", 24.0, False,
        SIZE_TO_LEVEL, output_lines, emitted, last_marker,
    )

    assert returned is None
    assert acc.parts == ["Understanding", "RAG"]
    assert acc.is_label is False
    assert emitted == []


def test_append_pdf_heading_line_merges_different_size_title_onto_label():
    """Case (b): the label's level survives the merge, in place."""
    acc = _acc()
    _start_pdf_heading(acc, ["5"], 30.0, is_label=True)
    output_lines, emitted, last_marker = _scratch()

    returned = _append_pdf_heading_line(
        acc, None, "The Chapter Title", 24.0, False,
        SIZE_TO_LEVEL, output_lines, emitted, last_marker,
    )

    assert returned is None
    assert acc.parts == ["5", "The Chapter Title"]
    # Running size moves to the title's; the level size stays the label's.
    assert acc.size == 24.0
    assert acc.level_size == 30.0
    assert acc.is_label is False
    assert emitted == []


def test_append_pdf_heading_line_does_not_stitch_two_bare_labels():
    # The label-on-label guard: two bare labels are not one heading.
    acc = _acc()
    _start_pdf_heading(acc, ["5"], 30.0, is_label=True)
    output_lines, emitted, last_marker = _scratch()

    returned = _append_pdf_heading_line(
        acc, None, "6", 30.0, True,
        SIZE_TO_LEVEL, output_lines, emitted, last_marker,
    )

    assert returned is None
    # The first label was flushed and emitted...
    assert emitted == [(1, "5", 30.0)]
    # ...and the second started a fresh accumulator.
    assert acc.parts == ["6"]
    assert acc.is_label is True


def test_append_pdf_heading_line_flushes_on_new_heading():
    # A heading at a different size that is not a merge case: flush and start.
    acc = _acc()
    _start_pdf_heading(acc, ["Introduction"], 24.0, is_label=False)
    output_lines, emitted, last_marker = _scratch()

    returned = _append_pdf_heading_line(
        acc, None, "Scope", 30.0, False,
        SIZE_TO_LEVEL, output_lines, emitted, last_marker,
    )

    assert returned is None
    assert emitted == [(2, "Introduction", 24.0)]
    assert output_lines == ["## Introduction", ""]
    assert acc.parts == ["Scope"]
    assert acc.size == 30.0


def test_append_pdf_heading_line_applies_pending_label():
    # With a label already held, the next line goes through _apply_pending_label
    # and the held label is returned as None (consumed).
    acc = _acc()
    pending = (1, "5", 30.0)
    output_lines, emitted, last_marker = _scratch()

    returned = _append_pdf_heading_line(
        acc, pending, "The Chapter Title", 24.0, False,
        SIZE_TO_LEVEL, output_lines, emitted, last_marker,
    )

    assert returned is None
    assert acc.parts == ["5", "The Chapter Title"]
    assert acc.level_size == 30.0


# ---------------------------------------------------------------------------
# 6. _stitch_pdf_block
# ---------------------------------------------------------------------------

def _block(*lines: tuple[str, float]) -> dict:
    """A pymupdf-shaped block: one span per line at the given size."""
    return {
        "type": 0,
        "lines": [
            {"spans": [{"text": text, "size": size}]} for text, size in lines
        ],
    }


def test_stitch_pdf_block_emits_heading_and_body():
    block = _block(("Chapter 5", 30.0), ("Body text here", 11.0))
    output_lines, emitted = [], []

    returned = _stitch_pdf_block(block, None, SIZE_TO_LEVEL, output_lines, emitted)

    assert returned is None
    assert emitted == [(1, "Chapter 5", 30.0)]
    assert output_lines == ["# Chapter 5", "", "Body text here"]


def test_stitch_pdf_block_holds_bare_label_across_blocks():
    # A block that is only a bare label holds it for the next block.
    output_lines, emitted = [], []

    returned = _stitch_pdf_block(_block(("5", 30.0)), None, SIZE_TO_LEVEL, output_lines, emitted)

    assert returned == (1, "5", 30.0)
    assert emitted == []
    assert output_lines == []


def test_stitch_pdf_block_merges_held_label_with_next_blocks_title():
    # Feeding the held label back in stitches it with the following title.
    output_lines, emitted = [], []
    pending = _stitch_pdf_block(_block(("5", 30.0)), None, SIZE_TO_LEVEL, output_lines, emitted)
    assert pending == (1, "5", 30.0)

    returned = _stitch_pdf_block(
        _block(("The Chapter Title", 24.0)), pending, SIZE_TO_LEVEL, output_lines, emitted
    )

    assert returned is None
    # The chapter keeps the label's level (H1), not the title's (H2).
    assert emitted == [(1, "5 The Chapter Title", 30.0)]
    assert output_lines == ["# 5 The Chapter Title", ""]


def test_stitch_pdf_block_stitches_wrapped_heading():
    # Two lines at the same heading size inside one block are one heading.
    output_lines, emitted = [], []

    returned = _stitch_pdf_block(
        _block(("Understanding", 24.0), ("RAG", 24.0)), None, SIZE_TO_LEVEL, output_lines, emitted
    )

    assert returned is None
    assert emitted == [(2, "Understanding RAG", 24.0)]


def test_stitch_pdf_block_emits_held_label_before_body():
    # A body line in the next block emits the held label, then the body.
    output_lines, emitted = [], []
    pending = _stitch_pdf_block(_block(("5", 30.0)), None, SIZE_TO_LEVEL, output_lines, emitted)

    returned = _stitch_pdf_block(
        _block(("Body text here", 11.0)), pending, SIZE_TO_LEVEL, output_lines, emitted
    )

    assert returned is None
    assert emitted == [(1, "5", 30.0)]
    assert output_lines == ["# 5", "", "Body text here"]


def test_stitch_pdf_block_skips_empty_lines():
    block = {
        "type": 0,
        "lines": [
            {"spans": [{"text": "   ", "size": 11.0}]},
            {"spans": [{"text": "Body text", "size": 11.0}]},
        ],
    }
    output_lines, emitted = [], []

    _stitch_pdf_block(block, None, SIZE_TO_LEVEL, output_lines, emitted)

    assert output_lines == ["Body text"]
    assert emitted == []
