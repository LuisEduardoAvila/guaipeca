"""Document converter using markitdown.

Converts PDF, DOCX, PPTX, XLSX, HTML and other formats to markdown.
.md and .txt files pass through directly.
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import re
import zipfile
from collections import Counter
from pathlib import Path

logger = logging.getLogger(__name__)

# Extensions that pass through without conversion
PASSTHROUGH_EXTS = {".md", ".txt", ".markdown"}

# Extensions that markitdown can handle
CONVERTIBLE_EXTS = {
    ".pdf", ".docx", ".doc", ".pptx", ".ppt",
    ".xlsx", ".xls", ".html", ".htm", ".csv",
    ".json", ".xml", ".zip",
}

# Zip decompression caps.  The declared sizes in the central directory are
# only a cheap pre-check; markitdown's ArchiveLimits enforce the same byte
# budget on the bytes actually read, including nested archives.  There is no
# compressed-size *ratio* check: ordinary text deflates far beyond 10x (a
# 10 KB .txt is ~160 bytes), so a ratio rejects legitimate archives.  The
# absolute cap bounds expansion on its own.
_MAX_ZIP_MEMBERS = 1000
_MAX_ZIP_UNCOMPRESSED = 200 * 1024 * 1024  # 200 MB absolute
_MAX_ZIP_DEPTH = 16  # mirrors markitdown's ArchiveLimits.max_depth

# Minimum font size difference (points) between body text and a heading
_HEADING_SIZE_THRESHOLD = 2.0
# Minimum text length for a heading candidate (avoid noise)
_HEADING_MIN_TEXT_LEN = 2
# Fraction of the page height treated as the header/footer margin.  A bare
# one-character label is only accepted as a section label when it falls inside
# the text body: page numbers sit in these margins at heading-like sizes, and
# admitting them would emit "## 1", "## 2", ... as real section boundaries
# (and can add a spurious heading level that fails size clustering).
_PAGE_MARGIN_FRACTION = 0.08
# Maximum heading levels to emit (H1–H6)
_MAX_HEADING_LEVELS = 6
# A heading line that is *only* a section/chapter label (e.g. "5", "5.2",
# "A.1", "Chapter 5") and nothing else.  Oracle FCCS manuals typeset the chapter
# number and the chapter title as adjacent heading-sized lines in the SAME
# block but at DIFFERENT font sizes (e.g. 30pt number + 24pt title), so the
# size-equality stitcher never joins them.  Such a bare label is merged with
# the following heading line(s) so the emitted heading carries both.
# Kept deliberately narrow: only pure structural labels, never prose.
_BARE_SECTION_LABEL = re.compile(
    r"^(?:chapter|section|appendix|part)?\s*(?:[0-9]+(?:\.[0-9]+)*|[A-Z]\.[0-9]+(?:\.[0-9]+)*)\.?$",
    re.IGNORECASE,
)

# Largest font-size drop accepted when a held bare label is merged with the
# title that follows it.  Oracle FCCS typesets the chapter number 6pt above the
# title (30pt number + 24pt title); a larger drop is not a chapter title and
# would otherwise bind an unrelated heading to the label.  The title may never
# be *larger* than the label.
_MAX_LABEL_TITLE_GAP = 6.0

# Conversion-cache format marker.  Bump this whenever the heading-detection
# output changes, so cached markdown produced by an older converter is
# ignored instead of silently reused.  The cache key is the source file's
# content hash; without this marker, re-uploading unchanged bytes after a
# converter fix would keep serving the stale conversion.
_CONVERTER_CACHE_MARKER = "converter-cache-v5"

# ---------------------------------------------------------------------------
# Heading-tree validation thresholds
#
# Re-calibrated 2026-09-22 against a REAL Oracle FCCS PDF:
#   /tmp/guaipeca-calib/fccs-epm-information-development-team.pdf
#   (1,349 pages, 42 MB) — the primary reference document.
# Plus tests/fixtures/test-doc.pdf (real 5-page Oracle manual excerpt).
# Synthetic fixtures (oracle-*-sim.pdf, deep-legit.pdf, good-hierarchy.pdf)
# are used only as contrast and are labelled as synthetic.
#
# See docs/heading-validation.md for the full calibration report with
# per-document measurements, threshold rationale, and margins.
#
# Measurements on REAL documents:
#
#   Document              Pages  Collapse  Saturation  MinGap  Valid?
#   ───────────────────   ─────  ────────  ──────────  ──────  ───────
#   FCCS Info Dev (real)   1349    0.030     0.149      2.0     YES
#   FCCS DIEPM (real)       871    0.000     0.239      2.0     YES
#   FCCS eCalc (real)       354    0.000     0.459      2.0     YES
#   FCCS FR Web (real)      233    0.167     0.140      2.0     YES
#   test-doc.pdf (real)       5    0.167     0.000      8.0     YES
#
# Synthetic fixtures (contrast only):
#
#   oracle-manual-sim        40    0.025     0.200      0.5     NO
#   oracle-template-sim      20    1.000     0.000      N/A     NO
#   deep-legit.pdf            3    0.167     0.000      1.5     YES
#   good-hierarchy.pdf        5    0.200     0.000      4.0     YES
#
# A heading tree is considered INVALID if ANY of these signals fire.
# When invalid, the converter falls back to markitdown for that document.
# ---------------------------------------------------------------------------

# Signal 1: Collapse ratio. Two sub-checks:
#   (a) No H2 headings at all → collapse = 1.0 (everything at one level).
#   (b) ≥3 heading levels exist but >50% of H2 sections have no H3+
#       children → the tree is flat where it should be deep.
# Sub-check (a) catches single-level docs (oracle-template-sim).
# Sub-check (b) catches the Ch.21 failure mode where many sizes map to
# levels but H2 sections don't nest into H3 subsections.
_COLLAPSE_RATIO_THRESHOLD = 0.50

# Signal 2: If the vast majority of headings sit at the max level (H6),
# the size mapping is saturating — too many distinct sizes crammed into
# 6 bins, with multiple sizes merged into H6.
# Calibrated on 4 REAL Oracle FCCS PDFs (2026-09-22):
#   - FCCS eCalc Guide (354p): 304/662 = 0.459 (deepest real doc)
#   - FCCS DIEPM Guide (871p): 171/714 = 0.239
#   - FCCS Info Dev (1349p): 169/1138 = 0.149
#   - FCCS FR Web (233p): 44/315 = 0.140
#   - test-doc.pdf (5p): 0/8 = 0.000
# Threshold 0.60 gives the deepest real doc (0.459) a 0.141 margin.
# The synthetic bad fixture oracle-manual-sim (0.200) is below this
# threshold but is still rejected by size-clustering (0.5pt gaps) and
# first-heading sanity (H6 first).  Depth-saturation is a secondary
# signal that catches only extreme cases (60%+ at max depth).
_DEPTH_SATURATION_THRESHOLD = 0.60

# Signal 3: If any two adjacent heading levels have font sizes within 1.0pt,
# the levels are too close to distinguish reliably (size clustering).
# Calibrated: oracle-manual-sim has 0.5pt gaps; deep-legit has 1.5pt;
# test-doc has 8.0pt; good-hierarchy has 4.0pt.
_MIN_SIZE_GAP_THRESHOLD = 1.0

# Signal 4: First-heading sanity check.  The previous "order anomaly"
# signal flagged ANY deeper heading appearing before a shallower one in
# document order.  This was broken: real Oracle manuals have a Table of
# Contents where chapter numbers are at the H5 font size (18pt), appearing
# before the first H4 body heading — a completely legitimate structure.
#
# The redesigned check only flags the FIRST heading in the document if it
# is unexpectedly deep (deeper than H3), which would indicate a mis-mapped
# size histogram.  This catches oracle-manual-sim (first heading = H6)
# while passing the real FCCS PDF (first heading = H1).
#
# Level jumps (H1 → H6 with no intermediate levels) are NOT flagged here
# because they can occur legitimately when a document has a TOC or
# front-matter section at a different font size than body chapters.


class Converter:
    """Document converter using markitdown."""

    def __init__(self, cache_dir: str | None = None):
        """
        Args:
            cache_dir: Directory to cache converted output. If None, no caching.
        """
        self.cache_dir = Path(cache_dir) if cache_dir else None
        if self.cache_dir:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._markitdown = None
        self._pymupdf_available = None

    @property
    def markitdown(self):
        """Lazy-load markitdown on first use."""
        if self._markitdown is None:
            try:
                from markitdown import MarkItDown
                self._markitdown = MarkItDown()
            except ImportError:
                raise ImportError(
                    "markitdown is not installed. "
                    "Install with: pip install markitdown or markitdown[all]"
                )
        return self._markitdown

    def _file_hash(self, file_path: str) -> str:
        """SHA256 hash of file content for caching."""
        h = hashlib.sha256()
        with open(file_path, "rb") as f:
            for chunk in iter(lambda: f.read(8192), b""):
                h.update(chunk)
        return h.hexdigest()

    def _cache_path(self, file_path: str, file_hash: str) -> Path | None:
        """Get cache file path for a given source file.

        The name embeds both the source content hash and a converter-format
        marker, so a change to the heading-detection output (marker bump)
        automatically bypasses cached markdown from an older converter.
        """
        if not self.cache_dir:
            return None
        safe_name = Path(file_path).stem.replace("/", "_").replace("\\", "_")
        return self.cache_dir / f"{safe_name}_{file_hash[:16]}_{_CONVERTER_CACHE_MARKER}.md"

    def _convert_pdf_with_headings(self, file_path: str) -> str:
        """Convert PDF using pymupdf with font-based heading detection.

        Two-pass approach:
        1. Build a font-size histogram across all pages to identify body text
           vs heading sizes.
        2. Re-iterate pages, emitting markdown with # markers for heading-sized
           text and plain text for body content.

        Falls back to markitdown if pymupdf is unavailable, extracts no text,
        no heading sizes are detected (uniform-font document), or the emitted
        heading tree fails validation (see _validate_heading_tree).
        """
        if self._pymupdf_available is None:
            try:
                import pymupdf
                self._pymupdf_available = True
            except ImportError:
                self._pymupdf_available = False
                logger.warning(
                    "pymupdf not installed; falling back to markitdown for PDF. "
                    "Install with: pip install pymupdf"
                )

        if not self._pymupdf_available:
            result = self.markitdown.convert(file_path)
            return result.text_content or ""

        import pymupdf

        doc = pymupdf.open(file_path)

        # --- Phase 1: Font size histogram ---
        size_histogram: dict[float, int] = {}
        # One-character bare labels are collected separately and only admitted
        # to the histogram below, with corroboration.  Each entry carries the
        # set of font sizes in the label's enclosing block so a chapter number
        # (alone in its block) can be told apart from a numbered-list marker
        # (sharing its block with body-sized list text).
        label_candidates: list[tuple[float, set[float]]] = []
        for page in doc:
            page_dict = page.get_text("dict")
            page_height = page.rect.height
            for block in page_dict.get("blocks", []):
                if block.get("type", 0) != 0:  # skip image blocks
                    continue
                block_sizes = {
                    round(span["size"], 1)
                    for line in block.get("lines", [])
                    for span in line.get("spans", [])
                    if span["text"].strip()
                }
                for line in block.get("lines", []):
                    for span in line.get("spans", []):
                        text = span["text"].strip()
                        span_bbox = span.get("bbox")
                        # A span in the top or bottom margin is a running
                        # header or page number, never a section label, and
                        # must not enter the histogram at ANY length.  The
                        # length filter below only catches single-digit page
                        # numbers; "10", "11" and "12" are two characters and
                        # would otherwise register the footer size as a
                        # heading size on any document of 10+ pages.
                        in_margin = span_bbox is not None and (
                            span_bbox[3] <= page_height * _PAGE_MARGIN_FRACTION
                            or span_bbox[1] >= page_height * (1 - _PAGE_MARGIN_FRACTION)
                        )
                        if in_margin:
                            continue
                        size = round(span["size"], 1)
                        # Short spans are normally noise, but a bare section
                        # label ("5", the chapter number of a single-digit
                        # chapter) is one character and must still register
                        # its font size.  Otherwise a label size that appears
                        # nowhere else is dropped from size_to_level, the
                        # label reads as body text, and the cross-block merge
                        # never sees it.  Admission is deferred: a numbered
                        # list marker is also one character, so the exception
                        # fires only with the corroboration applied below.
                        if len(text) < _HEADING_MIN_TEXT_LEN:
                            if _BARE_SECTION_LABEL.match(text):
                                label_candidates.append((size, block_sizes))
                            continue
                        size_histogram[size] = (
                            size_histogram.get(size, 0) + len(text)
                        )

        if not size_histogram:
            doc.close()
            logger.info(f"pymupdf extracted no text from {file_path}, falling back to markitdown")
            result = self.markitdown.convert(file_path)
            return result.text_content or ""

        # Body text = most common size by total character count
        body_size = max(size_histogram, key=size_histogram.get)

        # Heading sizes = sizes significantly larger than body text
        heading_sizes = sorted(
            [s for s in size_histogram if s > body_size + _HEADING_SIZE_THRESHOLD],
            reverse=True,
        )

        # Admit one-character bare labels only when the layout corroborates
        # that they are chapter labels and not numbered-list markers:
        #   * the label's block must be heading-only.  A list marker is set
        #     next to its body-sized list text, so body-sized text in the
        #     block means "not a chapter number".
        #   * the label's size must sit within _MAX_LABEL_TITLE_GAP *above* a
        #     corroborated heading size.  A chapter number is typeset larger
        #     than its title, and the title supplies that corroborating size;
        #     a list marker is normally smaller than the real heading.  Asking
        #     for corroboration at the *same* size would be vacuous, because
        #     that size is then already a heading size.
        admitted: dict[float, int] = {}
        for size, block_sizes in label_candidates:
            if size in size_histogram:
                continue
            block_heading_only = all(
                s > body_size + _HEADING_SIZE_THRESHOLD for s in block_sizes
            )
            above_heading = any(
                0 < size - h <= _MAX_LABEL_TITLE_GAP for h in heading_sizes
            )
            if block_heading_only and above_heading:
                admitted[size] = admitted.get(size, 0) + 1
        if admitted:
            size_histogram.update(admitted)
            heading_sizes = sorted(
                [s for s in size_histogram if s > body_size + _HEADING_SIZE_THRESHOLD],
                reverse=True,
            )

        # If no heading sizes detected, fall back to markitdown (uniform font)
        if not heading_sizes:
            doc.close()
            logger.info(
                f"No heading sizes detected in {file_path} "
                f"(body={body_size}pt, all text similar size), using markitdown"
            )
            result = self.markitdown.convert(file_path)
            return result.text_content or ""

        # Map heading sizes to levels (largest → H1, next → H2, ...)
        size_to_level = {
            s: min(i + 1, _MAX_HEADING_LEVELS)
            for i, s in enumerate(heading_sizes[:_MAX_HEADING_LEVELS])
        }

        logger.info(
            f"PDF heading detection: body={body_size}pt, "
            f"{len(size_to_level)} heading levels: {size_to_level}"
        )

        # --- Phase 2: Emit markdown with heading markers ---
        #
        # Heading line-wrap stitching:
        # Oracle PDFs wrap long titles across 2+ physical lines.  pymupdf
        # groups the lines of a wrapped heading into a single *block* (with
        # type=0) containing multiple *line* entries at the same heading
        # font size.  We exploit this block structure: within a block we
        # collect consecutive heading-sized lines and join them into ONE
        # logical heading before emitting.  This is more reliable than
        # size+punctuation heuristics because the block boundary is a
        # structural signal from the PDF layout engine, not an inference.
        #
        # Measurement on 4 real Oracle FCCS PDFs (2026-09-22):
        #   - 0 blocks mix heading-sized lines with body-sized lines
        #     (heading and body are always in separate blocks)
        #   - cross-block heading-size adjacency is extremely rare
        #     (1 case in 200 pages, TOC numbers in separate blocks)
        # So stitching is confined to lines *within* a single block.
        #
        output_lines: list[str] = []
        emitted_headings: list[tuple[int, str, float]] = []  # (level, text, size)
        # A bare section label is held until the following block, where it may
        # be merged with its title.  Document scope, so the label survives both
        # block and page boundaries.
        pending_label: tuple[int, str, float] | None = None
        for page in doc:
            page_dict = page.get_text("dict")
            page_height = page.rect.height
            for block in page_dict.get("blocks", []):
                if block.get("type", 0) != 0:
                    continue

                # Collect heading-sized and body lines within this block.
                # Consecutive heading-sized lines are stitched into a single
                # logical heading.  Two cases merge:
                #   (a) identical size — e.g. a title wrapped onto 2 lines
                #   (b) a BARE SECTION LABEL ("5", "5.2", "A") followed
                #       immediately by heading-sized text at a DIFFERENT size
                #       — Oracle FCCS emits "30pt chapter number + 24pt title".
                #       The number's size wins for level mapping (it is the
                #       chapter level), and the label is kept in the text.
                heading_parts: list[str] = []  # accumulator for stitched heading
                heading_size: float | None = None  # size of the most recent line
                # Size used to map the logical heading to a markdown level.
                # Normally equal to heading_size, but when a bare chapter label
                # is merged with a differently-sized title (case b), the label's
                # size is retained here so the chapter keeps its level (H2)
                # instead of being demoted to the title's level (H3).  That
                # keeps the chunker's H2 section boundaries intact.
                heading_level_size: float | None = None
                heading_is_label = False  # current heading is a bare label
                # Track the last emitted marker for duplicate suppression
                # (output_lines[-1] is always blank after heading emission).
                last_marker: list[str | None] = [None]

                def _flush_heading(
                    _last_marker: list[str | None] = last_marker,
                    hold_label: bool = False,
                ) -> None:
                    """Emit and reset the pending heading accumulator.

                    With *hold_label*, a bare label is stored in
                    ``pending_label`` (document scope) instead of being emitted,
                    so the next block's title can merge with it.
                    """
                    nonlocal heading_parts, heading_size, heading_level_size, heading_is_label, pending_label
                    if heading_parts:
                        if (
                            heading_is_label
                            and len(heading_parts) == 1
                            and hold_label
                            and pending_label is None
                        ):
                            text = " ".join(heading_parts)
                            level = size_to_level.get(
                                heading_level_size if heading_level_size is not None else heading_size,
                                2,
                            )
                            pending_label = (level, text, heading_size)
                        else:
                            _emit_heading(
                                heading_parts,
                                heading_level_size if heading_level_size is not None else heading_size,
                                size_to_level,
                                output_lines, emitted_headings,
                                _last_marker,
                            )
                    heading_parts = []
                    heading_size = None
                    heading_level_size = None
                    heading_is_label = False

                for line in block.get("lines", []):
                    spans = [s for s in line.get("spans", []) if s["text"].strip()]
                    if not spans:
                        continue

                    max_size = max(round(s["size"], 1) for s in spans)
                    line_text = "".join(s["text"] for s in spans).strip()

                    if not line_text:
                        continue

                    # A line in the top/bottom margin is a running header,
                    # footer or page number, so it is body text even when its
                    # font size matches a real heading.  Phase 1 keeps margin
                    # spans out of the histogram, but a document whose real
                    # headings share the footer's size would otherwise emit
                    # every page number as a heading ("## 1" ... "## 12").
                    line_bbox = line.get("bbox")
                    in_margin = line_bbox is not None and (
                        line_bbox[3] <= page_height * _PAGE_MARGIN_FRACTION
                        or line_bbox[1] >= page_height * (1 - _PAGE_MARGIN_FRACTION)
                    )

                    if max_size in size_to_level and not in_margin:
                        # Heading-sized line.
                        is_bare_label = bool(_BARE_SECTION_LABEL.match(line_text))
                        if not heading_parts:
                            # Check for a pending bare label from the previous
                            # block.
                            if pending_label is not None:
                                _, label_text, label_size = pending_label
                                if is_bare_label:
                                    # Two bare labels in a row (e.g. a TOC's
                                    # chapter numbers) are separate headings;
                                    # never stitch them into one.
                                    _emit_heading(
                                        [label_text],
                                        label_size,
                                        size_to_level,
                                        output_lines, emitted_headings,
                                        last_marker,
                                    )
                                    pending_label = None
                                    heading_parts = [line_text]
                                    heading_size = max_size
                                    heading_level_size = max_size
                                    heading_is_label = True
                                elif (
                                    max_size <= label_size
                                    and label_size - max_size <= _MAX_LABEL_TITLE_GAP
                                ):
                                    # Merge label + title into one heading.
                                    # Seed the accumulator with BOTH parts and
                                    # let _flush_heading emit it once through
                                    # _emit_heading, so last_marker, hyphen
                                    # joining and duplicate suppression all
                                    # apply. Emitting inline here as well
                                    # double-emitted the title.
                                    #
                                    # The same merge applies when the title is
                                    # a different size (Oracle FCCS chapters
                                    # 10+ put the number and title in separate
                                    # blocks at 30pt/24pt): the label's size
                                    # carries the chapter level, the title's
                                    # size is used for subsequent wrapped
                                    # lines.  A title larger than the label, or
                                    # more than _MAX_LABEL_TITLE_GAP below it,
                                    # is not a continuation.
                                    pending_label = None
                                    heading_parts = [label_text, line_text]
                                    heading_size = max_size
                                    heading_level_size = label_size
                                    heading_is_label = False
                                else:
                                    # The following heading is not this label's
                                    # title (it is larger, or too far below):
                                    # emit the held label standalone and start
                                    # the new heading.
                                    _emit_heading(
                                        [label_text],
                                        label_size,
                                        size_to_level,
                                        output_lines, emitted_headings,
                                        last_marker,
                                    )
                                    pending_label = None
                                    heading_parts = [line_text]
                                    heading_size = max_size
                                    heading_level_size = max_size
                                    heading_is_label = is_bare_label
                            else:
                                # Start a new heading.
                                heading_parts = [line_text]
                                heading_size = max_size
                                heading_level_size = max_size
                                heading_is_label = is_bare_label
                        elif (
                            heading_is_label
                            and max_size != heading_size
                            and not is_bare_label
                            and max_size <= heading_size
                            and heading_size - max_size <= _MAX_LABEL_TITLE_GAP
                        ):
                            # Case (b): bare label followed by the title at a
                            # different size — merge, keep the label's level.
                            # Adopt the title's size for the running accumulator
                            # so subsequent lines (e.g. the wrapped tail of a
                            # long title) accumulate via case (a) instead of
                            # being flushed as a new heading.  heading_level_size
                            # still holds the label's size, so the emitted
                            # heading keeps the chapter's level.
                            heading_parts.append(line_text)
                            heading_is_label = False
                            heading_size = max_size
                        elif max_size == heading_size and not (
                            heading_is_label and is_bare_label
                        ):
                            # Case (a): wrapped title, same size — accumulate.
                            # The label-on-label guard only applies when the
                            # accumulator IS a bare label: two bare labels in a
                            # row are separate headings and must not stitch.
                            # A normal wrapped heading whose tail happens to
                            # look like a label ("Chapter" + "5") is still one
                            # heading, so requiring ``not is_bare_label`` here
                            # split it (found in adversarial review).
                            heading_parts.append(line_text)
                            heading_is_label = False
                        else:
                            # Genuinely different heading (or a new bare
                            # label): flush and start new.
                            _flush_heading()
                            heading_parts = [line_text]
                            heading_size = max_size
                            heading_level_size = max_size
                            heading_is_label = is_bare_label
                    else:
                        # Body-sized line.  A held label is standalone, so
                        # emit it first, then flush any running heading.
                        if pending_label is not None:
                            _emit_heading(
                                [pending_label[1]],
                                pending_label[2],
                                size_to_level,
                                output_lines, emitted_headings,
                                last_marker,
                            )
                            pending_label = None
                        _flush_heading()
                        output_lines.append(_escape_heading_marks(line_text))

                # End of block: hold a bare label so the next block can merge
                # its title, and flush any complete heading.
                _flush_heading(hold_label=True)

            # A label held at the bottom of a page is not a continuation of
            # anything on the next page: a footer or page number must not bind
            # to the next page's first heading.  Emit it standalone before the
            # page break.
            if pending_label is not None:
                _emit_heading(
                    [pending_label[1]],
                    pending_label[2],
                    size_to_level,
                    output_lines, emitted_headings,
                    [None],
                )
                pending_label = None
            output_lines.append("")  # page break separator

        doc.close()

        # --- Phase 3: Validate the emitted heading tree ---
        if emitted_headings:
            is_valid, reasons = _validate_heading_tree(emitted_headings, size_to_level)
            if not is_valid:
                logger.warning(
                    f"Heading tree validation failed for {file_path}: "
                    f"{'; '.join(reasons)}. Falling back to markitdown."
                )
                result = self.markitdown.convert(file_path)
                return result.text_content or ""

        return "\n".join(output_lines)

    def _convert_zip_safe(self, file_path: str) -> str:
        """Convert a .zip file with decompression-size limits.

        The central directory is checked first (cheap), then markitdown is
        given ``ArchiveLimits`` so the cap is enforced on the bytes actually
        read — a declared size can understate the real expansion, and nested
        archives only reveal their size during conversion.

        markitdown silently skips a member whose conversion fails (or whose
        compression it does not support) and still reports success.  The
        emitted markdown cannot prove that a member was converted: a member
        body may itself contain ``## File: <other member>``.  Conversion
        success is therefore recorded at the ``convert_stream`` boundary, and
        the expected member names come from walking the archive (including
        nested archives) rather than from string matching the output.  Any
        convertible member without a recorded conversion fails the archive.
        """
        from markitdown import (
            ArchiveLimitExceeded,
            ArchiveLimits,
            FileConversionException,
            MarkItDown,
        )

        with zipfile.ZipFile(file_path, "r") as zf:
            # Check member count
            members = zf.infolist()
            member_count = len(members)
            if member_count > _MAX_ZIP_MEMBERS:
                raise ValueError(
                    f"Zip file has {member_count} members (max {_MAX_ZIP_MEMBERS}). "
                    f"Refusing to extract to avoid resource exhaustion."
                )

            # Absolute cap on the declared total.  No compressed-size ratio:
            # ordinary text compresses far more than 10x, so a ratio rejected
            # legitimate archives.  The byte budget on actual reads below is
            # what bounds expansion.
            total_uncompressed = sum(info.file_size for info in members)
            if total_uncompressed > _MAX_ZIP_UNCOMPRESSED:
                raise ValueError(
                    f"Zip file uncompressed size {total_uncompressed} bytes "
                    f"exceeds cap {_MAX_ZIP_UNCOMPRESSED} bytes. Refusing extraction."
                )

            # Walk every nesting level to learn which convertible members
            # must produce content.  This also rejects member compression
            # markitdown would skip (only stored/deflated are readable).
            expected = _walk_expected_zip_members(
                zf, budget=_ZipWalkBudget(_MAX_ZIP_UNCOMPRESSED)
            )

        # The declared-size check above is a cheap rejection for the outer
        # archive.  The byte budget for actual reads uses the absolute cap:
        # an inner archive's compressed size is tiny compared with what it
        # expands to, so reusing a compressed-size ratio here rejected
        # legitimate nested zips.  The ratio and depth guards stay at
        # markitdown's defaults so a highly compressible member still cannot
        # expand without bound, and the entry cap is the default total across
        # nesting (the outer member limit above is the cheaper first check).
        limits = ArchiveLimits(
            max_member_bytes=_MAX_ZIP_UNCOMPRESSED,
            max_total_bytes=_MAX_ZIP_UNCOMPRESSED,
            max_entries=10_000,
        )

        # Convert through a dedicated MarkItDown instance whose
        # ``convert_stream`` records the members that really converted.  The
        # ZipConverter calls that method for every member at every nesting
        # level, so a skipped member cannot be hidden by another member's
        # body text.
        recorder = _ZipMemberRecorder()
        mirror = MarkItDown()
        original_convert_stream = mirror.convert_stream

        def _recording_convert_stream(stream, *, stream_info=None, **kwargs):
            result = original_convert_stream(
                stream, stream_info=stream_info, **kwargs
            )
            recorder.record(stream_info, result)
            return result

        mirror.convert_stream = _recording_convert_stream
        try:
            result = mirror.convert(file_path, archive_limits=limits)
        except ArchiveLimitExceeded as exc:
            raise ValueError(
                f"Zip file expanded beyond the decompression cap ({exc}); "
                f"refusing extraction."
            ) from exc
        except FileConversionException as exc:
            # A lying central directory surfaces here as a CRC/metadata
            # mismatch rather than as ArchiveLimitExceeded.
            raise ValueError(
                f"Zip file could not be safely converted (corrupt or over the cap): {exc}"
            ) from exc
        finally:
            mirror.convert_stream = original_convert_stream

        markdown_text = result.text_content or ""

        missing = expected - recorder.converted
        if missing:
            raise ValueError(
                "Zip member(s) could not be converted and would be silently "
                f"dropped: {', '.join(sorted(missing.elements()))}. "
                "Refusing to index partial content."
            )
        # An archive whose convertible members all converted to empty text is
        # refused rather than indexed as a path-only document.
        if any(not info.is_dir() for info in members) and not recorder.has_text:
            raise ValueError(
                "Zip file produced no convertible text (members were skipped "
                "or unsupported). Refusing to index an empty document."
            )
        return markdown_text

    def convert(self, file_path: str) -> str:
        """
        Convert a file to markdown text.

        Args:
            file_path: Path to the source file.

        Returns:
            Markdown text string.

        Raises:
            ValueError: If file extension is not supported.
            Exception: If conversion fails.
        """
        file_path = os.path.expanduser(file_path)
        ext = Path(file_path).suffix.lower()

        # Passthrough for markdown and text
        if ext in PASSTHROUGH_EXTS:
            with open(file_path, "r", encoding="utf-8", errors="replace") as f:
                return f.read()

        # Check if convertible
        if ext not in CONVERTIBLE_EXTS:
            raise ValueError(f"Unsupported file extension: {ext}")

        # Check cache
        fhash = self._file_hash(file_path)
        cache_file = self._cache_path(file_path, fhash)
        if cache_file and cache_file.exists():
            logger.debug(f"Cache hit: {file_path}")
            return cache_file.read_text(encoding="utf-8")

        # Convert: pymupdf for PDFs (heading detection), markitdown for everything else
        logger.debug(f"Converting: {file_path}")
        try:
            if ext == ".pdf":
                markdown_text = self._convert_pdf_with_headings(file_path)
            elif ext == ".zip":
                markdown_text = self._convert_zip_safe(file_path)
            else:
                result = self.markitdown.convert(file_path)
                markdown_text = result.text_content or ""
        except Exception as e:
            logger.error(f"Conversion failed for {file_path}: {e}")
            raise

        # Cache result
        if cache_file:
            cache_file.write_text(markdown_text, encoding="utf-8")

        return markdown_text

    def can_convert(self, file_path: str, allowed_extensions: list[str]) -> bool:
        """Check if a file should be converted based on extension allowlist."""
        ext = Path(file_path).suffix.lower()
        return ext in allowed_extensions


def _join_hyphenated(text: str) -> str:
    """Rejoin a title that was wrapped at a hyphen during PDF typesetting.

    Oracle PDFs sometimes break a hyphenated word or compound across lines,
    e.g. "Decision-" / "Making" or "Server-" / "Side Groovy".  When the
    stitcher joins the physical lines it leaves a hyphen followed by a space;
    this collapses the spurious whitespace so the heading reads as one word.
    """
    return re.sub(r"(?<=[A-Za-z])-\s+(?=[A-Za-z])", "-", text)


def _escape_heading_marks(text: str) -> str:
    """Backslash-escape leading '#' markers on a non-heading (body) line.

    Code samples and ASCII tables in Oracle PDFs frequently contain literal
    '#' characters - shell/SQL comments (e.g. "# befExport.py"), CSV headers
    ("# Type of Operation,Artifact Name,..."), separator rules.  Emitted
    verbatim into the markdown these turn into ATX headings, which the
    chunker then mistakes for real section boundaries, corrupting
    heading_path, section_id, get_toc and section_mode.

    Only a genuine markdown heading (1-6 '#' followed by whitespace) is
    escaped; a mid-line '#' is left untouched.
    """
    return re.sub(r"^(#{1,6})(\s)", r"\\\1\2", text)


def _emit_heading(
    parts: list[str],
    size: float,
    size_to_level: dict[float, int],
    output_lines: list[str],
    emitted_headings: list[tuple[int, str, float]],
    last_marker: list[str | None] | None = None,
) -> None:
    """Emit a (possibly stitched) heading as a markdown line.

    Joins *parts* with a single space, maps *size* to a heading level,
    appends the markdown marker + blank line to *output_lines*, and records
    the heading in *emitted_headings* for later validation.

    Duplicate consecutive headings (same level + text) are suppressed.
    A title wrapped at a hyphen ("Decision- Making") is joined back together.

    *last_marker* is an optional single-element list that tracks the last
    emitted marker across calls (needed because ``output_lines[-1]`` is
    always a blank line after every heading emission).
    """
    text = _join_hyphenated(" ".join(parts))
    level = size_to_level[size]
    prefix = "#" * level
    marker = f"{prefix} {text}"
    # Suppress exact-duplicate consecutive headings.
    # We track the last marker in a list because output_lines[-1] is always
    # the blank line appended after the previous heading.
    if last_marker and last_marker[0] == marker:
        return
    output_lines.append(marker)
    output_lines.append("")  # blank line after heading
    emitted_headings.append((level, text, size))
    if last_marker:
        last_marker[0] = marker


def _validate_heading_tree(
    headings: list[tuple[int, str, float]],
    size_to_level: dict[float, int],
) -> tuple[bool, list[str]]:
    """Validate the emitted heading tree for structural correctness.

    Checks four signals:
    1. Collapse ratio: (a) zero H2 headings (all one level → 1.0), or
       (b) ≥3 heading levels but >50% of H2 sections have no H3+ children
       (flat tree where depth is expected).
    2. Depth saturation: >60% of headings at the max level (H6).
    3. Size clustering: any two adjacent heading levels with font sizes
       within 1.0pt of each other.
    4. First-heading sanity: the first heading in the document is deeper
       than H3, indicating a mis-mapped size histogram. (Previous signal
       flagged any deeper-before-shallower ordering, which false-positived
       on real Oracle manual TOC entries.)

    Args:
        headings: List of (level, text, font_size) tuples in document order.
        size_to_level: Mapping of font sizes to heading levels.

    Returns:
        (is_valid, reasons) — True if the tree passes all checks, else False
        with a list of human-readable failure reasons.
    """
    reasons: list[str] = []
    total = len(headings)

    if total == 0:
        return True, []  # no headings is handled by the caller

    # --- Signal 1: Collapse ratio ---
    h2_headings = [h for h in headings if h[0] == 2]
    distinct_levels = {h[0] for h in headings}

    if not h2_headings:
        # No H2 headings at all — everything is at one level
        collapse_ratio = 1.0
    elif len(distinct_levels) >= 3:
        # ≥3 levels: check if H2 sections actually have H3+ children.
        # Walk the heading list and count H2 sections that are followed
        # by at least one H3+ heading before the next H2.
        h2_with_children = 0
        h2_count = 0
        for i, (level, _, _) in enumerate(headings):
            if level == 2:
                h2_count += 1
                # Look ahead: is there an H3+ before the next H2/H1?
                has_child = False
                for j in range(i + 1, len(headings)):
                    next_level = headings[j][0]
                    if next_level <= 2:
                        break  # next H2 or H1 — section ends
                    if next_level >= 3:
                        has_child = True
                        break
                if has_child:
                    h2_with_children += 1
        collapse_ratio = 1.0 - (h2_with_children / h2_count) if h2_count else 1.0
    else:
        # ≤2 levels: flat but potentially correct. Don't flag.
        collapse_ratio = 0.0

    if collapse_ratio > _COLLAPSE_RATIO_THRESHOLD:
        reasons.append(
            f"collapse ratio {collapse_ratio:.2f} > {_COLLAPSE_RATIO_THRESHOLD}"
        )

    # --- Signal 2: Depth saturation ---
    level_counts = Counter(h[0] for h in headings)
    max_level_count = level_counts.get(_MAX_HEADING_LEVELS, 0)
    depth_saturation_ratio = max_level_count / total if total > 0 else 0.0

    if depth_saturation_ratio > _DEPTH_SATURATION_THRESHOLD:
        reasons.append(
            f"depth saturation {depth_saturation_ratio:.2f} > "
            f"{_DEPTH_SATURATION_THRESHOLD} ({max_level_count}/{total} at H{_MAX_HEADING_LEVELS})"
        )

    # --- Signal 3: Size clustering ---
    sizes_sorted = sorted(size_to_level.keys(), reverse=True)
    if len(sizes_sorted) >= 2:
        for i in range(len(sizes_sorted) - 1):
            gap = round(sizes_sorted[i] - sizes_sorted[i + 1], 1)
            if gap <= _MIN_SIZE_GAP_THRESHOLD:
                reasons.append(
                    f"size clustering: levels {size_to_level[sizes_sorted[i]]} "
                    f"({sizes_sorted[i]}pt) and {size_to_level[sizes_sorted[i + 1]]} "
                    f"({sizes_sorted[i + 1]}pt) are within {gap:.1f}pt"
                )
                break  # one violation is enough

    # --- Signal 4: First-heading sanity check ---
    # Only check if the very first heading is unexpectedly deep (H4+),
    # which indicates a mis-mapped size histogram. We do NOT check
    # document-order interleaving (e.g. H5 before H4) because real
    # Oracle manuals legitimately have TOC entries at heading font
    # sizes that appear before body-text headings at a different level.
    # Measured: real FCCS PDF has H5 TOC entries on page 3 before the
    # first H4 on page 48 — this is normal, not an anomaly.
    if headings[0][0] > 3:
        reasons.append(
            f"first heading is H{headings[0][0]} (expected H1-H3); "
            f"size histogram may be mis-mapped"
        )

    is_valid = len(reasons) == 0
    return is_valid, reasons


def _is_junk_zip_member(name: str) -> bool:
    """True for archive entries that are directories or OS metadata."""
    return (
        not name
        or name.rsplit("/", 1)[-1].startswith("._")
        or "__MACOSX/" in name
    )


class _ZipWalkBudget:
    """Byte budget for guaipeca's own nested-archive walk.

    ``ArchiveLimits`` bounds what markitdown reads while converting; the
    completeness walk opens nested archives itself to learn their member
    names, so it needs the same absolute bound.
    """

    def __init__(self, total_bytes: int) -> None:
        self.remaining = total_bytes

    def read_member(self, zf: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
        if info.file_size < 0 or info.file_size > self.remaining:
            raise ValueError(
                "Zip file expands beyond the decompression cap while "
                "inspecting nested archives. Refusing extraction."
            )
        with zf.open(info) as source:
            data = source.read(self.remaining + 1)
        if len(data) > self.remaining:
            raise ValueError(
                "Zip file expands beyond the decompression cap while "
                "inspecting nested archives. Refusing extraction."
            )
        self.remaining -= len(data)
        return data


def _walk_expected_zip_members(
    zf: zipfile.ZipFile,
    *,
    budget: _ZipWalkBudget,
    depth: int = 0,
) -> Counter[str]:
    """Return the basenames of every convertible member in the archive tree.

    markitdown silently skips a member it cannot read, and the emitted
    markdown cannot prove presence because a member body may contain another
    member's ``## File:`` header.  Walk the central directories instead and
    require an explicit conversion success for every name collected here.
    Nested archives are opened recursively so a skip inside one is caught too.

    Members with an extension the pipeline does not convert (e.g. images) are
    not required, and a member using compression ZIP cannot read is rejected
    only when its extension is one the pipeline requires.
    """
    if depth > _MAX_ZIP_DEPTH:
        raise ValueError(
            "Zip file nesting is too deep to validate. Refusing extraction."
        )
    required_exts = CONVERTIBLE_EXTS | PASSTHROUGH_EXTS
    expected: Counter[str] = Counter()
    for info in zf.infolist():
        name = info.filename
        if info.is_dir() or _is_junk_zip_member(name):
            continue
        ext = Path(name).suffix.lower()
        if ext not in required_exts:
            continue
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise ValueError(
                f"Zip member {name!r} uses unsupported compression "
                f"{info.compress_type} and would be silently dropped. "
                "Refusing to index partial content."
            )
        if ext == ".zip":
            data = budget.read_member(zf, info)
            try:
                with zipfile.ZipFile(io.BytesIO(data), "r") as nested:
                    expected.update(
                        _walk_expected_zip_members(
                            nested, budget=budget, depth=depth + 1
                        )
                    )
            except zipfile.BadZipFile as exc:
                raise ValueError(
                    f"Zip member {name!r} is a corrupt nested archive. "
                    "Refusing to index partial content."
                ) from exc
        else:
            expected[Path(name).name] += 1
    return expected


class _ZipMemberRecorder:
    """Track which zip members markitdown actually converted.

    Recorded at the ``convert_stream`` boundary, which is the only
    spoof-proof signal: the merged markdown can contain a fake ``## File:``
    header supplied by another member's body.
    """

    def __init__(self) -> None:
        self.converted: Counter[str] = Counter()
        self.has_text = False

    def record(self, stream_info, result) -> None:
        if result is None:
            return
        name = (stream_info.filename if stream_info else None) or ""
        self.converted[name] += 1
        if (result.markdown or "").strip():
            self.has_text = True
