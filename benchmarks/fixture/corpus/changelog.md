# Changelog

## [1.2.0] — 2026-11-15

- Added hybrid search mode (BM25 + FAISS fusion).
- Added table-aware chunking for Markdown documents.
- Improved incremental indexing performance by 40%.

## [1.1.0] — 2026-09-01

- Added support for PDF ingestion via `pymupdf`.
- Fixed race condition in concurrent index reads.
- Added `--config` CLI flag for custom configuration paths.

## [1.0.0] — 2026-06-20

- Initial release with dense (FAISS) search and Markdown support.
