"""_scan_files must not index symlinked files (SP-6, guaipeca#68).

A symlink dropped into a corpus directory used to be indexed like any other
file, so a link to ``/etc/passwd`` (or anything else outside the corpus) became
searchable content. ``os.walk`` already refuses to follow directory symlinks;
file symlinks now get the same treatment. A symlinked directory in the corpus
must still not be followed.
"""

from __future__ import annotations

import os

import pytest

from guaipeca.config import ChunkingConfig, CorpusConfig, IndexingConfig
from guaipeca.index import CorpusIndex

pytestmark = pytest.mark.skipif(
    not hasattr(os, "symlink"), reason="platform has no symlinks"
)


def _index_for(corpus_dir):
    return CorpusIndex(
        corpus=CorpusConfig(name="scan", path=str(corpus_dir), extensions=[".md"]),
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(corpus_dir / "data")),
        embedding_service=object(),
    )


def test_symlinked_file_inside_corpus_is_not_scanned(tmp_path):
    corpus_dir = tmp_path / "corpus"
    corpus_dir.mkdir()
    (corpus_dir / "real.md").write_text("# Real\n", encoding="utf-8")

    outside = tmp_path / "outside.md"
    outside.write_text("# Outside\n", encoding="utf-8")
    link = corpus_dir / "link.md"
    os.symlink(outside, link)

    files = _index_for(corpus_dir)._scan_files()

    assert str(corpus_dir / "real.md") in files
    assert str(link) not in files
    assert str(outside) not in files


def test_symlinked_directory_is_still_not_followed(tmp_path):
    corpus_dir = tmp_path / "corpus"
    corpus_dir.mkdir()
    outside_dir = tmp_path / "elsewhere"
    outside_dir.mkdir()
    (outside_dir / "hidden.md").write_text("# Hidden\n", encoding="utf-8")

    link_dir = corpus_dir / "linked-dir"
    os.symlink(outside_dir, link_dir, target_is_directory=True)

    files = _index_for(corpus_dir)._scan_files()

    assert files == []
