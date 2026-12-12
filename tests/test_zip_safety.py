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
        monkeypatch.setattr(converter_module, "_ZIP_COMPRESSION_RATIO", 1e9)
        zip_path = self._make_zip(tmp_path, member_count=1, member_size=2000)
        converter = Converter()
        with pytest.raises(ValueError, match="uncompressed size"):
            converter._convert_zip_safe(zip_path)

    def test_ratio_cap_rejected(self, tmp_path, monkeypatch):
        """A high-ratio archive is rejected even below the absolute cap."""
        monkeypatch.setattr(converter_module, "_MAX_ZIP_UNCOMPRESSED", 200 * 1024 * 1024)
        monkeypatch.setattr(converter_module, "_ZIP_COMPRESSION_RATIO", 2)
        # ~100 KB of repeated text deflates to a few hundred bytes.
        zip_path = self._make_zip(
            tmp_path,
            member_count=1,
            member_size=100 * 1024,
            compression=zipfile.ZIP_DEFLATED,
        )
        converter = Converter()
        with pytest.raises(ValueError, match="uncompressed size"):
            converter._convert_zip_safe(zip_path)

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

    @pytest.mark.parametrize(
        "compression",
        [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA],
        ids=["bzip2", "lzma"],
    )
    def test_unsupported_compression_rejected(self, tmp_path, compression):
        """BZIP2/LZMA members are rejected, not silently skipped.

        markitdown's generic zip converter catches the per-member
        UnsupportedFormatException and continues, returning only the header.
        A successful upload would then index a document with missing content.
        """
        zip_path = self._make_zip(
            tmp_path, member_count=1, member_size=100, compression=compression
        )
        converter = Converter()
        with pytest.raises(ValueError, match="unsupported compression"):
            converter._convert_zip_safe(zip_path)

    def test_pdf_member_requires_pdf_support(self, tmp_path, monkeypatch):
        """A PDF member on a core install fails instead of silently dropping.

        A core install without ``markitdown[pdf]`` makes markitdown fall back
        to the plain-text converter, so the PDF content is raw bytes, not
        extracted text.  The conversion must refuse rather than report
        success.  The availability check is patched so the test is
        deterministic whether or not the pdf extra is installed.
        """
        monkeypatch.setattr(
            converter_module, "_markitdown_pdf_available", lambda: False, raising=False
        )
        zip_path = str(tmp_path / "with-pdf.zip")
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("notes.txt", "text that still converts")
            zf.writestr("report.pdf", b"%PDF-1.4 not actually parsed")

        converter = Converter()
        with pytest.raises(ValueError, match="PDF support"):
            converter._convert_zip_safe(zip_path)

    def test_unconvertible_pdf_member_is_not_silently_dropped(self, tmp_path, monkeypatch):
        """A PDF member that ends up as raw bytes fails the conversion.

        Even when the dependency check passes, markitdown can silently fall
        back to plain text (raw ``%PDF`` bytes) for a corrupt member.  That
        must be rejected rather than indexed as if it were document text.
        """
        monkeypatch.setattr(
            converter_module, "_markitdown_pdf_available", lambda: True, raising=False
        )
        zip_path = str(tmp_path / "with-broken-pdf.zip")
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("notes.txt", "text that still converts")
            zf.writestr("broken.pdf", b"%PDF-1.4 this is not a real PDF")

        converter = Converter()
        with pytest.raises(ValueError, match="broken.pdf"):
            converter._convert_zip_safe(zip_path)

    def test_nested_archive_with_unsupported_member_rejected(self, tmp_path):
        """Unsupported compression inside a nested archive is rejected.

        Regression: the outer-only check saw ``inner.zip`` as a single
        deflated member and never inspected its BZIP2 payload, so markitdown
        skipped the nested member and returned success with the text dropped.
        """
        inner_path = tmp_path / "inner-bzip2.zip"
        with zipfile.ZipFile(inner_path, "w") as zf:
            zf.writestr("secret.txt", "hidden", compress_type=zipfile.ZIP_BZIP2)

        outer_path = tmp_path / "outer-bzip2.zip"
        with zipfile.ZipFile(outer_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(inner_path, "inner.zip")

        converter = Converter()
        with pytest.raises(ValueError, match="unsupported compression"):
            converter._convert_zip_safe(str(outer_path))

    def test_metadata_nested_archive_is_validated(self, tmp_path):
        """__MACOSX metadata is not emitted but its nested archive is checked."""
        inner_path = tmp_path / "metadata-inner.zip"
        with zipfile.ZipFile(inner_path, "w") as zf:
            zf.writestr("secret.txt", "hidden", compress_type=zipfile.ZIP_BZIP2)

        outer_path = tmp_path / "metadata-outer.zip"
        with zipfile.ZipFile(outer_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(inner_path, "__MACOSX/inner.zip")
            zf.writestr("notes.txt", "visible")

        converter = Converter()
        with pytest.raises(ValueError, match="unsupported compression"):
            converter._convert_zip_safe(str(outer_path))

    def test_metadata_member_does_not_require_conversion(self, tmp_path):
        """A non-convertible macOS metadata file does not reject a valid zip."""
        zip_path = tmp_path / "with-metadata.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("notes.txt", "visible content")
            zf.writestr("__MACOSX/._notes.docx", b"\x00\x05\x16\x07 metadata")

        converter = Converter()
        result = converter._convert_zip_safe(str(zip_path))
        assert "visible content" in result
        assert "__MACOSX" not in result

    def test_nested_pdf_member_requires_pdf_support(self, tmp_path, monkeypatch):
        """A PDF nested one archive deep is detected by content."""
        monkeypatch.setattr(
            converter_module, "_markitdown_pdf_available", lambda: False, raising=False
        )
        inner_path = tmp_path / "inner-pdf.zip"
        with zipfile.ZipFile(inner_path, "w") as zf:
            zf.writestr("notes.txt", "still converts")
            zf.writestr("report.pdf", b"%PDF-1.4 not actually parsed")

        outer_path = tmp_path / "outer-pdf.zip"
        with zipfile.ZipFile(outer_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(inner_path, "inner.zip")

        converter = Converter()
        with pytest.raises(ValueError, match="PDF support"):
            converter._convert_zip_safe(str(outer_path))

    def test_nested_unconvertible_pdf_is_not_silently_dropped(self, tmp_path, monkeypatch):
        """A nested PDF that fails conversion rejects the whole archive."""
        monkeypatch.setattr(
            converter_module, "_markitdown_pdf_available", lambda: True, raising=False
        )
        inner_path = tmp_path / "inner-broken.zip"
        with zipfile.ZipFile(inner_path, "w") as zf:
            zf.writestr("broken.pdf", b"%PDF-1.4 this is not a real PDF")

        outer_path = tmp_path / "outer-broken.zip"
        with zipfile.ZipFile(outer_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(inner_path, "inner.zip")

        converter = Converter()
        with pytest.raises(ValueError, match="broken.pdf"):
            converter._convert_zip_safe(str(outer_path))

    @pytest.mark.parametrize(
        "member_name",
        ["report.pdf ", "report.pdf.", "report.bin", "report.pdf.bak", "report"],
        ids=["trailing-space", "trailing-dot", "renamed-bin", "backup-suffix", "no-suffix"],
    )
    def test_disguised_pdf_member_detected_by_content(
        self, tmp_path, monkeypatch, member_name
    ):
        """A PDF is recognised by its bytes, not just a ``.pdf`` suffix.

        Regression: suffix-only detection let these members fall through to the
        plain-text converter, which indexed the raw ``%PDF`` bytes.
        """
        monkeypatch.setattr(
            converter_module, "_markitdown_pdf_available", lambda: False, raising=False
        )
        zip_path = tmp_path / "disguised.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr(member_name, b"%PDF-1.4 raw pdf bytes")

        converter = Converter()
        with pytest.raises(ValueError, match="PDF support"):
            converter._convert_zip_safe(str(zip_path))

    def test_member_text_cannot_mask_a_dropped_member(self, tmp_path, monkeypatch):
        """Integrity is decided per member, not by scanning rendered markdown.

        Regression: a text member containing ``## File: broken.pdf`` made the
        old output scan believe the dropped PDF was present.
        """
        monkeypatch.setattr(
            converter_module, "_markitdown_pdf_available", lambda: True, raising=False
        )
        zip_path = tmp_path / "masked.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("notes.txt", "## File: broken.pdf\n\nnot the real content")
            zf.writestr("broken.pdf", b"%PDF-1.4 this is not a real PDF")

        converter = Converter()
        with pytest.raises(ValueError, match="broken.pdf"):
            converter._convert_zip_safe(str(zip_path))

    def test_legitimate_nested_archive_output_is_preserved(self, tmp_path):
        """The recursive walk keeps the nested section headers users expect."""
        inner_path = tmp_path / "inner-out.zip"
        with zipfile.ZipFile(inner_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("doc.txt", "hello world " * 20)

        outer_path = tmp_path / "outer-out.zip"
        with zipfile.ZipFile(outer_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(inner_path, "inner.zip")
            zf.writestr("notes.txt", "top level text")

        converter = Converter()
        result = converter._convert_zip_safe(str(outer_path))
        assert "## File: inner.zip" in result
        assert "## File: doc.txt" in result
        assert "hello world" in result
        assert "## File: notes.txt" in result
