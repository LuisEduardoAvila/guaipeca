"""Tests for return_mode parameter: chunks, documents, auto.

Tests cover:
1. chunks mode (backward compatibility)
2. documents mode (deduplication, full text, best score)
3. auto mode (threshold-based switching)
4. MCP tool schema and integration
5. Edge cases
6. Config
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import yaml

from guaipeca.config import (
    GuaipecaConfig, CorpusConfig, ChunkingConfig, IndexingConfig,
    SearchConfig,
)
from guaipeca.search import Searcher


# ===========================================================================
# 1. chunks mode (backward compatibility)
# ===========================================================================

class TestChunksMode:
    """Test that return_mode='chunks' preserves existing behavior."""

    def test_chunks_mode_returns_chunks(self, indexed_corpus):
        """chunks mode should return chunk-level results."""
        searcher = indexed_corpus
        result = searcher.search("embedding", top_k=5, return_mode="chunks")
        assert "error" not in result
        assert result["total"] > 0
        assert result["return_mode"] == "chunks"
        # Each result should have chunk-level fields
        for r in result["results"]:
            assert "chunk_id" in r
            assert "summary" in r
            assert "location" in r
            assert "score" in r

    def test_default_mode_is_chunks(self, indexed_corpus):
        """Without return_mode, behavior should be chunks."""
        searcher = indexed_corpus
        result = searcher.search("embedding", top_k=3)
        assert result["return_mode"] == "chunks"

    def test_chunks_mode_results_sorted_by_score(self, indexed_corpus):
        """chunks mode results should be sorted by score descending."""
        searcher = indexed_corpus
        result = searcher.search("vector retrieval", top_k=5, return_mode="chunks")
        scores = [r["score"] for r in result["results"]]
        assert scores == sorted(scores, reverse=True)


# ===========================================================================
# 2. documents mode
# ===========================================================================

class TestDocumentsMode:
    """Test return_mode='documents'."""

    def test_documents_mode_returns_documents(self, indexed_corpus):
        """documents mode should return document-level results."""
        searcher = indexed_corpus
        result = searcher.search("embedding", top_k=10, return_mode="documents")
        assert "error" not in result
        assert result["total"] > 0
        assert result["return_mode"] == "documents"
        # Each result should have document-level fields
        for r in result["results"]:
            assert "source_path" in r
            assert "corpus" in r
            assert "topic" in r
            assert "score" in r
            assert "text" in r
            assert "char_count" in r
            assert "matched_chunks" in r
            # Should NOT have chunk-level fields
            assert "chunk_id" not in r
            assert "summary" not in r

    def test_documents_mode_deduplicates_by_source(self, indexed_corpus):
        """documents mode should deduplicate by source_path."""
        searcher = indexed_corpus
        result = searcher.search("embedding", top_k=20, return_mode="documents")
        source_paths = [r["source_path"] for r in result["results"]]
        # No duplicate source paths
        assert len(source_paths) == len(set(source_paths)), \
            f"Duplicate source paths: {source_paths}"

    def test_documents_mode_has_full_text(self, indexed_corpus):
        """documents mode should return full document text."""
        searcher = indexed_corpus
        result = searcher.search("embedding", top_k=10, return_mode="documents")
        for r in result["results"]:
            assert len(r["text"]) > 0, "Document text is empty"
            assert r["char_count"] == len(r["text"]), \
                "char_count doesn't match text length"

    def test_documents_mode_score_is_best_chunk_score(self, indexed_corpus):
        """Document score should be the best (highest) chunk score from that document."""
        searcher = indexed_corpus
        # Get chunk results
        chunk_result = searcher.search("embedding", top_k=20, return_mode="chunks")
        # Get document results
        doc_result = searcher.search("embedding", top_k=20, return_mode="documents")

        # For each document, find all chunks from that source and verify score
        for doc in doc_result["results"]:
            source_path = doc["source_path"]
            chunk_scores = [
                r["score"] for r in chunk_result["results"]
                if r["location"].split("#")[0] == source_path
            ]
            if chunk_scores:
                assert doc["score"] == max(chunk_scores), \
                    f"Document score {doc['score']} != max chunk score {max(chunk_scores)}"

    def test_documents_mode_results_sorted_by_score(self, indexed_corpus):
        """documents mode results should be sorted by score descending."""
        searcher = indexed_corpus
        result = searcher.search("vector retrieval", top_k=10, return_mode="documents")
        scores = [r["score"] for r in result["results"]]
        assert scores == sorted(scores, reverse=True)

    def test_documents_mode_matched_chunks_count(self, indexed_corpus):
        """matched_chunks should count how many chunks came from that document."""
        searcher = indexed_corpus
        chunk_result = searcher.search("embedding", top_k=20, return_mode="chunks")
        doc_result = searcher.search("embedding", top_k=20, return_mode="documents")

        for doc in doc_result["results"]:
            source_path = doc["source_path"]
            expected_count = sum(
                1 for r in chunk_result["results"]
                if r["location"].split("#")[0] == source_path
            )
            assert doc["matched_chunks"] == expected_count, \
                f"matched_chunks {doc['matched_chunks']} != expected {expected_count}"

    def test_documents_mode_file_text_matches_disk(self, indexed_corpus):
        """Document text should match the file content on disk.

        Plain-text sources (.md/.txt/.markdown) are returned verbatim, so the
        returned text must equal the on-disk bytes. Converted formats (PDF,
        DOCX, ...) are returned as converted markdown, so byte-equality does
        not apply -- assert only that non-empty text was produced.
        """
        searcher = indexed_corpus
        result = searcher.search("embedding", top_k=10, return_mode="documents")
        assert result["total"] > 0
        for r in result["results"]:
            ext = os.path.splitext(r["source_path"])[1].lower()
            assert r["text"], f"Empty document text for {r['source_path']}"
            if ext in (".md", ".txt", ".markdown"):
                with open(r["source_path"], "r", encoding="utf-8") as f:
                    disk_text = f.read()
                assert r["text"] == disk_text, \
                    f"Document text doesn't match file on disk: {r['source_path']}"


# ===========================================================================
# 3. auto mode
# ===========================================================================

class TestAutoMode:
    """Test return_mode='auto'."""

    def test_auto_returns_chunks_when_small(self, indexed_corpus):
        """auto should return chunks when total size is below threshold."""
        searcher = indexed_corpus
        # Use a high max_chars to ensure chunks are returned
        result = searcher.search("embedding", top_k=3, return_mode="auto", max_chars=1000000)
        assert result["return_mode"] == "chunks"
        assert result["total"] > 0
        for r in result["results"]:
            assert "chunk_id" in r

    def test_auto_returns_documents_when_large(self, indexed_corpus):
        """auto should return documents when total size exceeds threshold."""
        searcher = indexed_corpus
        # Use a very low max_chars to force documents mode
        result = searcher.search("embedding", top_k=10, return_mode="auto", max_chars=1)
        assert result["return_mode"] == "documents"
        assert result["total"] > 0
        for r in result["results"]:
            assert "source_path" in r
            assert "text" in r

    def test_auto_uses_config_max_chars_default(self, indexed_corpus):
        """auto should use config search.max_chars when max_chars param not given."""
        searcher = indexed_corpus
        # Config default is 8000
        result = searcher.search("embedding", top_k=5, return_mode="auto")
        # With default 8000 threshold and small test corpus, likely chunks
        assert result["return_mode"] in ("chunks", "documents")
        assert result["total"] > 0


# ===========================================================================
# 4. MCP tool schema and integration
# ===========================================================================

class TestMCPReturnMode:
    """Test the MCP search tool with return_mode parameter."""

    def test_search_tool_schema_has_return_mode(self):
        """Search tool schema should include return_mode parameter."""
        from guaipeca.mcp_server import TOOLS
        search_tool = next(t for t in TOOLS if t["name"] == "search")
        assert "return_mode" in search_tool["inputSchema"]["properties"]
        assert search_tool["inputSchema"]["properties"]["return_mode"]["type"] == "string"
        assert search_tool["inputSchema"]["properties"]["return_mode"]["default"] == "chunks"

    def test_mcp_search_passes_return_mode_documents(self, indexed_corpus):
        """MCP search should pass return_mode to searcher."""
        from guaipeca.mcp_server import GuaipecaMCPServer
        server = GuaipecaMCPServer.__new__(GuaipecaMCPServer)
        server.config = indexed_corpus.config
        server.searcher = indexed_corpus

        result = server._handle_tool_call({
            "name": "search",
            "arguments": {"query": "embedding", "return_mode": "documents", "top_k": 10},
        })
        content = result["content"][0]["text"]
        data = json.loads(content)
        assert data["return_mode"] == "documents"
        assert data["total"] > 0

    def test_mcp_search_default_return_mode(self, indexed_corpus):
        """MCP search without return_mode should default to chunks."""
        from guaipeca.mcp_server import GuaipecaMCPServer
        server = GuaipecaMCPServer.__new__(GuaipecaMCPServer)
        server.config = indexed_corpus.config
        server.searcher = indexed_corpus

        result = server._handle_tool_call({
            "name": "search",
            "arguments": {"query": "embedding"},
        })
        content = result["content"][0]["text"]
        data = json.loads(content)
        assert data["return_mode"] == "chunks"

    def test_mcp_search_auto_mode(self, indexed_corpus):
        """MCP search with auto mode should work."""
        from guaipeca.mcp_server import GuaipecaMCPServer
        server = GuaipecaMCPServer.__new__(GuaipecaMCPServer)
        server.config = indexed_corpus.config
        server.searcher = indexed_corpus

        result = server._handle_tool_call({
            "name": "search",
            "arguments": {"query": "embedding", "return_mode": "auto", "max_chars": 1},
        })
        content = result["content"][0]["text"]
        data = json.loads(content)
        assert data["return_mode"] == "documents"


# ===========================================================================
# 5. Edge cases
# ===========================================================================

class TestReturnModeEdgeCases:
    """Test edge cases for return_mode."""

    def test_invalid_return_mode(self, indexed_corpus):
        """Invalid return_mode should return error."""
        searcher = indexed_corpus
        result = searcher.search("embedding", top_k=5, return_mode="invalid")
        assert "error" in result
        assert "Invalid return_mode" in result["error"]

    def test_documents_mode_no_results(self, indexed_corpus):
        """documents mode with no matching results should return empty list."""
        searcher = indexed_corpus
        result = searcher.search("zzzznonexistentterm12345", top_k=5, return_mode="documents")
        # Should return empty results, not an error
        assert "error" not in result or result.get("total", 0) == 0
        assert result["return_mode"] == "documents"

    def test_auto_mode_no_results(self, indexed_corpus):
        """auto mode with no results should return empty list."""
        searcher = indexed_corpus
        result = searcher.search("zzzznonexistentterm12345", top_k=5, return_mode="auto")
        assert "error" not in result or result.get("total", 0) == 0

    def test_documents_mode_preserves_corpus_and_topic(self, indexed_corpus):
        """documents mode should include corpus and topic fields."""
        searcher = indexed_corpus
        result = searcher.search("embedding", top_k=10, return_mode="documents")
        for r in result["results"]:
            assert r["corpus"] == "test-docs"
            assert isinstance(r["topic"], str)

    def test_documents_mode_with_hybrid(self, indexed_corpus):
        """documents mode should work with hybrid search."""
        searcher = indexed_corpus
        result = searcher.search(
            "consolidation", top_k=10, return_mode="documents", hybrid=True
        )
        assert "error" not in result
        assert result["return_mode"] == "documents"
        assert result.get("hybrid") is True
        assert result["total"] > 0


# ===========================================================================
# 6. Config tests
# ===========================================================================

class TestMaxCharsConfig:
    """Test search.max_chars configuration."""

    def test_max_chars_default(self):
        """SearchConfig should default max_chars to 8000."""
        cfg = SearchConfig()
        assert cfg.max_chars == 8000

    def test_max_chars_from_yaml(self, tmp_path):
        """Config should parse max_chars from YAML."""
        config_data = {
            "corpora": [
                {"name": "test", "path": str(tmp_path), "extensions": [".md"]}
            ],
            "search": {
                "max_chars": 5000,
            },
        }
        config_path = tmp_path / "test-config.yaml"
        config_path.write_text(yaml.dump(config_data))
        cfg = GuaipecaConfig.from_yaml(str(config_path))
        assert cfg.search.max_chars == 5000

    def test_max_chars_default_when_not_in_yaml(self, tmp_path):
        """Config without max_chars should use default 8000."""
        config_data = {
            "corpora": [
                {"name": "test", "path": str(tmp_path), "extensions": [".md"]}
            ],
            "search": {
                "hybrid": True,
            },
        }
        config_path = tmp_path / "test-config.yaml"
        config_path.write_text(yaml.dump(config_data))
        cfg = GuaipecaConfig.from_yaml(str(config_path))
        assert cfg.search.max_chars == 8000

    def test_max_chars_validation_invalid(self, tmp_path):
        """Invalid max_chars should raise ValueError."""
        config_data = {
            "corpora": [
                {"name": "test", "path": str(tmp_path), "extensions": [".md"]}
            ],
            "search": {
                "max_chars": 0,
            },
        }
        config_path = tmp_path / "test-config.yaml"
        config_path.write_text(yaml.dump(config_data))
        with pytest.raises(ValueError, match="max_chars"):
            GuaipecaConfig.from_yaml(str(config_path))


# ===========================================================================
# 7. `#` in a source path (guaipeca#237)
# ===========================================================================

HASH_DOC_BODY = "# My Doc\n\n## Section\n\nThe kumquat protocol runs over UDP.\n"


@pytest.fixture(scope="module")
def hash_path_corpus(tmp_path_factory, embedder, converter):
    """Corpus with ``#`` in both basename and directory, plus a plain control.

    A ``#`` in a file name is legal POSIX and the index records the path
    verbatim; the defect pinned here is in document-mode collapsing, so the
    fixture only has to get such files indexed.
    """
    corpus_dir = tmp_path_factory.mktemp("hash-in-path") / "corpus"
    corpus_dir.mkdir()
    (corpus_dir / "my#doc.md").write_text(HASH_DOC_BODY, encoding="utf-8")
    (corpus_dir / "dir#with#hash").mkdir()
    (corpus_dir / "dir#with#hash" / "inner.md").write_text(
        HASH_DOC_BODY, encoding="utf-8"
    )
    (corpus_dir / "plain.md").write_text(HASH_DOC_BODY, encoding="utf-8")

    config = GuaipecaConfig(
        corpora=[
            CorpusConfig(
                name="hashes",
                path=str(corpus_dir),
                topic="test",
                extensions=[".md"],
            )
        ],
        indexing=IndexingConfig(
            data_dir=str(tmp_path_factory.mktemp("hash-in-path-data"))
        ),
    )
    searcher = Searcher(config=config, embedding_service=embedder, converter=converter)
    stats = searcher.index_corpus(corpus_name="hashes")
    assert "error" not in stats, stats
    assert stats["errors"] == [], stats
    assert stats["files_indexed"] == 3, stats
    return searcher, corpus_dir


class TestHashInSourcePath:
    """document/auto output keeps documents whose path contains ``#`` (guaipeca#237).

    Every expected count is derived from the same run's chunk results, so a
    fixture whose heading structure changes cannot silently make these tests
    stale. ``r["source_path"]`` is the field under test; ``location`` is not
    read anywhere here (it is a display string).
    """

    QUERY = "kumquat protocol"
    TOP_K = 20

    def _subject(self, corpus_dir) -> str:
        return str(corpus_dir / "my#doc.md")

    def _dir_subject(self, corpus_dir) -> str:
        return str(corpus_dir / "dir#with#hash" / "inner.md")

    def _control(self, corpus_dir) -> str:
        return str(corpus_dir / "plain.md")

    def _chunk_hits(self, searcher, source_path: str) -> list[dict]:
        result = searcher.search(self.QUERY, top_k=self.TOP_K, return_mode="chunks")
        assert "error" not in result, result
        return [r for r in result["results"] if r["source_path"] == source_path]

    def _doc_result(self, searcher) -> dict:
        result = searcher.search(self.QUERY, top_k=self.TOP_K, return_mode="documents")
        assert "error" not in result, result
        return result

    def _doc_rows(self, searcher, source_path: str) -> list[dict]:
        return [
            r for r in self._doc_result(searcher)["results"]
            if r["source_path"] == source_path
        ]

    def _auto_size(self, searcher) -> int:
        chunk_result = searcher.search(
            self.QUERY, top_k=self.TOP_K, return_mode="chunks"
        )
        assert "error" not in chunk_result, chunk_result
        size = searcher._estimate_chunks_size(chunk_result["results"])
        assert size > 1, f"corpus chunk text too small to straddle: {size}"
        return size

    def test_hash_document_row_present(self, hash_path_corpus):
        """A document whose path contains `#` gets one document row, counted."""
        searcher, corpus_dir = hash_path_corpus
        subject = self._subject(corpus_dir)
        result = self._doc_result(searcher)

        assert result["return_mode"] == "documents"
        subject_rows = [r for r in result["results"] if r["source_path"] == subject]
        assert len(subject_rows) == 1, (
            f"expected exactly one document row for {subject!r}, got "
            f"{[r['source_path'] for r in result['results']]}"
        )
        assert result["total"] == len(result["results"])
        assert result["total"] >= 2, result

    def test_hash_directory_document_row_present(self, hash_path_corpus):
        """A `#` in a directory component yields one exact-path document row."""
        searcher, corpus_dir = hash_path_corpus
        subject = self._dir_subject(corpus_dir)
        result = self._doc_result(searcher)

        subject_rows = [r for r in result["results"] if r["source_path"] == subject]
        assert len(subject_rows) == 1, (
            f"expected exactly one document row for {subject!r}, got "
            f"{[r['source_path'] for r in result['results']]}"
        )
        assert result["total"] == len(result["results"])
        assert result["total"] >= 3, result

    def test_hash_chunks_envelope_and_source_paths(self, hash_path_corpus):
        """The chunks envelope is complete and every `#` path is present."""
        searcher, corpus_dir = hash_path_corpus
        result = searcher.search(self.QUERY, top_k=self.TOP_K, return_mode="chunks")

        assert "error" not in result, result
        assert result["return_mode"] == "chunks"
        assert result["total"] == len(result["results"]), result
        source_paths = {r["source_path"] for r in result["results"]}
        assert self._subject(corpus_dir) in source_paths, source_paths
        assert self._dir_subject(corpus_dir) in source_paths, source_paths

    def test_hash_matched_chunks_equals_same_run_chunk_hits(self, hash_path_corpus):
        """`#` plus a heading groups under one key, not split and not merged."""
        searcher, corpus_dir = hash_path_corpus
        subject = self._subject(corpus_dir)

        chunk_hits = self._chunk_hits(searcher, subject)
        assert chunk_hits, f"fixture produced no chunk hits for {subject!r}"

        subject_rows = self._doc_rows(searcher, subject)
        assert len(subject_rows) == 1, (
            f"expected exactly one document row for {subject!r}, got "
            f"{[r['source_path'] for r in self._doc_result(searcher)['results']]}"
        )
        assert subject_rows[0]["matched_chunks"] == len(chunk_hits), (
            f"matched_chunks {subject_rows[0]['matched_chunks']} != same-run "
            f"chunk hits {len(chunk_hits)}"
        )

    def test_control_document_row_unchanged(self, hash_path_corpus):
        """A `#`-free document keeps its source_path, score and matched_chunks."""
        searcher, corpus_dir = hash_path_corpus
        control = self._control(corpus_dir)

        chunk_hits = self._chunk_hits(searcher, control)
        assert chunk_hits, f"fixture produced no chunk hits for {control!r}"

        control_rows = self._doc_rows(searcher, control)
        assert len(control_rows) == 1, (
            f"expected exactly one document row for {control!r}, got "
            f"{[r['source_path'] for r in self._doc_result(searcher)['results']]}"
        )
        assert control_rows[0]["matched_chunks"] == len(chunk_hits)
        assert control_rows[0]["score"] == max(r["score"] for r in chunk_hits)

    def test_auto_above_and_below_threshold_keeps_hash_document(
        self, hash_path_corpus
    ):
        """`auto` stays in chunks just above the size and collapses just below."""
        searcher, corpus_dir = hash_path_corpus
        subject = self._subject(corpus_dir)
        size = self._auto_size(searcher)

        above = searcher.search(
            self.QUERY, top_k=self.TOP_K, return_mode="auto", max_chars=size + 1
        )
        assert "error" not in above, above
        assert above["return_mode"] == "chunks"
        assert [r["source_path"] for r in above["results"]].count(subject) >= 1

        below = searcher.search(
            self.QUERY, top_k=self.TOP_K, return_mode="auto", max_chars=size - 1
        )
        assert "error" not in below, below
        assert below["return_mode"] == "documents"
        assert [r["source_path"] for r in below["results"]].count(subject) == 1

    def test_auto_at_threshold_collapses(self, hash_path_corpus):
        """Sizes equal to `max_chars` collapse (the predicate is a strict `<`)."""
        searcher, corpus_dir = hash_path_corpus
        subject = self._subject(corpus_dir)
        size = self._auto_size(searcher)

        at = searcher.search(
            self.QUERY, top_k=self.TOP_K, return_mode="auto", max_chars=size
        )
        assert "error" not in at, at
        assert at["return_mode"] == "documents"
        assert [r["source_path"] for r in at["results"]].count(subject) == 1
