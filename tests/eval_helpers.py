"""Shared helpers for the fixture benchmark tests.

The golden-set shape test and the semantic guard both need to know which files
the indexer would index. Sharing one implementation of that scan keeps the two
tests from disagreeing with each other and, more importantly, from disagreeing
with ``CorpusIndex`` about which files exist.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "src"))

from guaipeca.config import GuaipecaConfig
from guaipeca.index import CorpusIndex

FIXTURE_DIR = ROOT / "benchmarks" / "fixture"
CORPUS_DIR = FIXTURE_DIR / "corpus"


def fixture_config() -> GuaipecaConfig:
    """Load the fixture config with an absolute corpus path.

    ``config.yaml`` stores ``./benchmarks/fixture/corpus``, which only resolves
    from the repository root. Pytest does not promise that working directory,
    so pin the absolute path.
    """
    cfg = GuaipecaConfig.from_yaml(str(FIXTURE_DIR / "config.yaml"))
    cfg.corpora[0].path = str(CORPUS_DIR)
    return cfg


def scan_corpus_files(corpus_dir: str | Path | None = None) -> list[Path]:
    """Files the indexer's own predicate accepts under the fixture corpus.

    Uses ``CorpusIndex._scan_files`` so recursion, lowercase extensions,
    ``exclude_dirs`` and ``max_file_size`` are the indexer's rules, not a
    reimplementation. ``__new__`` avoids ``__init__``'s index_dir mkdir side
    effect in a test.
    """
    cfg = fixture_config()
    if corpus_dir is not None:
        cfg.corpora[0].path = str(corpus_dir)

    index = CorpusIndex.__new__(CorpusIndex)
    index.corpus = cfg.corpora[0]
    index.indexing = cfg.indexing
    return [Path(p) for p in index._scan_files()]
