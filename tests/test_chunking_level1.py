"""Level-1 heading semantics in ``_split_on_headings``.

A column-0 ``#`` line is the document title only until a ``##`` section has
opened.  Vertically flattened source (devdocs pages, and code comments inside
fenced blocks) carries ``# comment`` lines at column 0; before this rule each
one opened a phantom section whose heading was the comment text.
"""

from __future__ import annotations

from guaipeca.chunking import _split_on_headings


class TestLevel1Headings:
    def test_level1_before_section_is_title(self):
        """A leading ``#`` supplies the heading path of the pre-section chunk."""
        sections = _split_on_headings("# Guide\n\nintro\n\n## Part\n\nbody\n")
        assert sections[0][3] == ["Guide"]
        assert [s[0] for s in sections] == ["", "Part"]

    def test_level1_after_section_is_content(self):
        """A later ``#`` line stays inside the open ``##`` section."""
        sections = _split_on_headings("## Part\n\nbody\n\n# not a title\n\nmore\n")
        assert len(sections) == 1
        heading, text, _, path = sections[0]
        assert heading == "Part"
        assert path == ["Part"]
        assert "# not a title" in text

    def test_title_then_comment_inside_section_does_not_split(self):
        sections = _split_on_headings("# Title\n\n## Part\n\n# comment\n\nbody\n")
        assert [s[0] for s in sections] == ["", "Part"]
        assert "# comment" in sections[1][1]

    def test_multiple_level1_before_any_section(self):
        """All pre-section ``#`` lines are titles; the last one names the path."""
        sections = _split_on_headings("# A\n\ntext\n\n# B\n\nmore\n\n## C\n\nbody\n")
        assert [s[0] for s in sections] == ["", "C"]
        assert sections[0][3] == ["B"]

    def test_comment_heading_does_not_leak_into_heading_path(self):
        sections = _split_on_headings("## Part\n\n# MyResponseClass subclass.\n\nbody\n\n## Next\n\nx\n")
        assert [s[0] for s in sections] == ["Part", "Next"]
        assert sections[0][3] == ["Part"]
