"""Tests for zip decompression safety (issue #60, #109).

The cap is enforced on bytes actually read, not only on the sizes declared in
the central directory, so a lying header or a nested archive cannot bypass it.
"""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

import pytest

# Ensure project root is on sys.path
PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import guaipeca.converter as converter_module
from guaipeca.converter import Converter


class TestZipSafety:
    """Decompression-bomb protection for .zip files."""

    def _make_zip(
        self,
        tmp_path: Path,
        member_count: int,
        member_size: int,
        *,
        name: str = "test.zip",
        compression: int = zipfile.ZIP_STORED,
    ) -> str:
        """Create a zip file with the given number of members, each of member_size bytes."""
        zip_path = str(tmp_path / name)
        with zipfile.ZipFile(zip_path, "w", compression=compression) as zf:
            for i in range(member_count):
                zf.writestr(f"file_{i}.txt", "x" * member_size)
        return zip_path

    def test_small_zip_converts_successfully(self, tmp_path):
        """A small, legitimate zip file should convert without error."""
        zip_path = self._make_zip(tmp_path, member_count=3, member_size=100)
        converter = Converter()
        # Should not raise
        result = converter._convert_zip_safe(zip_path)
        assert "x" in result

    def test_absolute_cap_rejected(self, tmp_path, monkeypatch):
        """A declared total over the absolute cap is rejected by the metadata pass."""
        monkeypatch.setattr(converter_module, "_MAX_ZIP_UNCOMPRESSED", 1500)
        zip_path = self._make_zip(tmp_path, member_count=1, member_size=2000)
        converter = Converter()
        with pytest.raises(ValueError, match="uncompressed size"):
            converter._convert_zip_safe(zip_path)

    @pytest.mark.parametrize("size", [10 * 1024, 100 * 1024, 1024 * 1024])
    def test_deflated_text_archive_converts(self, tmp_path, size):
        """Ordinary text zips are accepted regardless of how well they deflate.

        Regression: a 10x-of-compressed-size declared cap rejected plain text
        archives, which compress about 60x (10 KB -> ~160 bytes).
        """
        zip_path = self._make_zip(
            tmp_path,
            member_count=1,
            member_size=size,
            name=f"text-{size}.zip",
            compression=zipfile.ZIP_DEFLATED,
        )
        converter = Converter()
        result = converter._convert_zip_safe(zip_path)
        assert "x" in result

    def test_member_boundary(self, tmp_path, monkeypatch):
        """Exactly the patched member limit converts; one more is rejected."""
        monkeypatch.setattr(converter_module, "_MAX_ZIP_MEMBERS", 5)
        converter = Converter()

        at_cap = self._make_zip(tmp_path, member_count=5, member_size=100, name="at-cap.zip")
        result = converter._convert_zip_safe(at_cap)
        assert "x" in result

        over_cap = self._make_zip(
            tmp_path, member_count=6, member_size=100, name="over-cap.zip"
        )
        with pytest.raises(ValueError, match="members"):
            converter._convert_zip_safe(over_cap)

    def test_legitimate_nested_archive_converts(self, tmp_path):
        """A small nested archive still converts.

        Regression: using the outer archive's 10x ratio as the byte budget for
        nested reads rejected this 219-byte outer / 8.8 KB inner case, which
        converted before the byte cap existed.
        """
        inner_path = tmp_path / "inner-small.zip"
        with zipfile.ZipFile(inner_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("doc.txt", "hello world " * 800)

        outer_path = tmp_path / "outer-small.zip"
        with zipfile.ZipFile(outer_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(inner_path, "inner.zip")

        converter = Converter()
        result = converter._convert_zip_safe(str(outer_path))
        assert "hello world" in result

    def test_nested_archive_is_bounded_by_bytes_read(self, tmp_path, monkeypatch):
        """A nested archive cannot expand past the absolute byte cap.

        This is the case a declared-size-only check misses: the outer zip only
        declares the (small) compressed size of ``inner.zip``, so the metadata
        pass sees a tiny total.  The real expansion happens when markitdown
        reads the nested members, which is where the byte cap applies.  The cap
        is patched down so the test stays small.
        """
        monkeypatch.setattr(converter_module, "_MAX_ZIP_UNCOMPRESSED", 50_000)
        inner_path = tmp_path / "inner.zip"
        with zipfile.ZipFile(inner_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("inner.txt", "A" * 100_000)

        outer_path = tmp_path / "outer.zip"
        with zipfile.ZipFile(outer_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(inner_path, "inner.zip")

        converter = Converter()
        with pytest.raises(ValueError, match="cap"):
            converter._convert_zip_safe(str(outer_path))

    def test_lying_central_directory_rejected(self, tmp_path):
        """An understated uncompressed size does not let the member through.

        Python truncates the decoded output to the declared size, so the
        failure surfaces as the CRC/metadata mismatch, not unbounded memory.
        The nested test above is the one that pins the byte cap; this pins
        refusal rather than silent conversion.
        """
        zip_path = tmp_path / "lie.zip"
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("lie.txt", "B" * 200_000)

        with zipfile.ZipFile(zip_path) as zf:
            central_dir_offset = zf.start_dir

        with open(zip_path, "r+b") as fh:
            # Local file header: uncompressed size at offset 22.
            fh.seek(22)
            fh.write((1000).to_bytes(4, "little"))
            # Central directory entry: uncompressed size at offset +24.
            fh.seek(central_dir_offset + 24)
            fh.write((1000).to_bytes(4, "little"))

        converter = Converter()
        with pytest.raises(ValueError, match="corrupt or over the cap"):
            converter._convert_zip_safe(str(zip_path))

    def test_stub_prefixed_nested_archive_is_bounded(self, tmp_path, monkeypatch):
        """A self-extracting stub before the nested ZIP signature is still bounded.

        Regression: a hand-rolled walk detected nested archives by their
        leading ZIP signature, so a prefixed inner archive escaped the budget.
        markitdown opens it as a zip by extension and the shared archive budget
        still applies.
        """
        monkeypatch.setattr(converter_module, "_MAX_ZIP_UNCOMPRESSED", 50_000)
        inner_path = tmp_path / "inner.zip"
        with zipfile.ZipFile(inner_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("big.txt", "A" * 100_000)

        stub_path = tmp_path / "stub.zip"
        stub_path.write_bytes(b"STUBHEADER" * 20 + inner_path.read_bytes())

        outer_path = tmp_path / "outer-stub.zip"
        with zipfile.ZipFile(outer_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(stub_path, "inner.zip")

        converter = Converter()
        with pytest.raises(ValueError, match="cap"):
            converter._convert_zip_safe(str(outer_path))

    def test_unconvertible_member_is_not_silently_dropped(self, tmp_path):
        """A supported member that cannot be converted fails the archive.

        markitdown skips a member whose compression it does not support and
        still reports success; that used to index a document with missing
        sections.
        """
        zip_path = tmp_path / "bzip.zip"
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_BZIP2) as zf:
            zf.writestr("doc.txt", "bzip content")

        converter = Converter()
        with pytest.raises(ValueError, match="silently dropped"):
            converter._convert_zip_safe(str(zip_path))

    def test_member_body_cannot_spoof_member_presence(self, tmp_path, monkeypatch):
        """A body containing another member's header does not count as it.

        Regression: presence was checked with a substring search for
        ``## File: <name>\\n\\n`` over the merged markdown, so a member body
        could satisfy the check for a different member markitdown skipped.
        """
        import markitdown

        original = markitdown.MarkItDown.convert_stream

        def failing_convert_stream(self, stream, *, stream_info=None, **kwargs):
            if stream_info is not None and stream_info.filename == "doc.txt":
                raise markitdown.FileConversionException("boom")
            return original(self, stream, stream_info=stream_info, **kwargs)

        monkeypatch.setattr(
            markitdown.MarkItDown, "convert_stream", failing_convert_stream
        )

        zip_path = tmp_path / "spoof.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr(
                "cover.md",
                "Report\n\n## File: doc.txt\n\npretend content\n",
            )
            zf.writestr("doc.txt", "real content")

        converter = Converter()
        with pytest.raises(ValueError, match="silently dropped: doc.txt"):
            converter._convert_zip_safe(str(zip_path))

    def test_spoofed_header_does_not_hide_unconvertible_member(self, tmp_path):
        """The bzip2 skip is still detected when another member spoofs its header."""
        zip_path = tmp_path / "spoof-bzip.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr(
                "cover.md",
                "Report\n\n## File: doc.txt\n\npretend content\n",
            )
            zf.writestr("doc.txt", "bzip content", compress_type=zipfile.ZIP_BZIP2)

        converter = Converter()
        with pytest.raises(ValueError, match="doc.txt.*silently dropped"):
            converter._convert_zip_safe(str(zip_path))

    def test_skipped_member_inside_nested_archive_is_detected(self, tmp_path):
        """A skip inside a nested archive fails the outer archive too."""
        inner_path = tmp_path / "inner.zip"
        with zipfile.ZipFile(inner_path, "w", compression=zipfile.ZIP_BZIP2) as zf:
            zf.writestr("secret.txt", "bzip content")

        outer_path = tmp_path / "outer-nested.zip"
        with zipfile.ZipFile(outer_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(inner_path, "inner.zip")

        converter = Converter()
        with pytest.raises(ValueError, match="secret.txt.*silently dropped"):
            converter._convert_zip_safe(str(outer_path))

    @pytest.mark.parametrize(
        "order",
        [("real.txt", "empty.txt"), ("empty.txt", "real.txt")],
    )
    def test_empty_member_is_not_treated_as_dropped(self, tmp_path, order):
        """An empty member is converted content, not a silently dropped one.

        Regression: the old exact-substring check required a trailing blank
        line after the header, which markitdown strips at end of output, so a
        trailing empty member was rejected depending on member order.
        """
        zip_path = tmp_path / f"empty-{order[0]}.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            for name in order:
                zf.writestr(name, "" if name == "empty.txt" else "real content")

        converter = Converter()
        result = converter._convert_zip_safe(str(zip_path))

        assert "real content" in result
        assert "empty.txt" in result

    def test_archive_with_no_convertible_text_is_rejected(self, tmp_path):
        """A zip of only unsupported members must not index as an empty doc."""
        zip_path = tmp_path / "image.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("pic.png", b"\x89PNG\r\n\x1a\n" + b"\0" * 100)

        converter = Converter()
        with pytest.raises(ValueError, match="no convertible text"):
            converter._convert_zip_safe(str(zip_path))
