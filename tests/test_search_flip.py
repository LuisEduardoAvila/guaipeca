"""AC2 + AC3: a flip under a live search, and adoption across processes.

AC2 — a search outstanding across a publish sees exactly one generation. The
reader is held between resolving the pointer and finishing its reads, the
pointer flips, and what the search returns must belong to one generation only.

AC3 — a request served by a long-running object adopts a generation published
by another *process* (the real shape of ``guaipeca index`` in a cron job).
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np
import yaml

from guaipeca import layout
from guaipeca.config import ChunkingConfig, CorpusConfig, IndexingConfig
from guaipeca.index import CorpusIndex

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC = PROJECT_ROOT / "src"


class StubEmbedder:
    dimensions = 8
    model_name = "stub"
    preprocess = False

    def embed(self, texts):
        return np.zeros((len(texts), 8), dtype=np.float32)

    def embed_query(self, text):
        return np.zeros(8, dtype=np.float32)

    def clear_cache(self):
        pass


def make_index(tmp_path, docs) -> CorpusIndex:
    return CorpusIndex(
        corpus=CorpusConfig(name="alpha", path=str(docs), extensions=[".md"]),
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        embedding_service=StubEmbedder(),
    )


def build_two_generations(tmp_path):
    """Generation A and generation B, with no document in common."""
    docs = tmp_path / "docs"
    docs.mkdir()

    (docs / "a.md").write_text(
        "# A\n\nshared introduction text\n\ngenone marker only here\n",
        encoding="utf-8",
    )
    writer = make_index(tmp_path, docs)
    writer.index(force=True)
    gen_a = writer.generation_dir

    (docs / "a.md").unlink()
    (docs / "b.md").write_text(
        "# B\n\nshared introduction text\n\ngentwo marker only here\n",
        encoding="utf-8",
    )
    writer.index(force=True)
    gen_b = writer.generation_dir
    assert gen_a != gen_b
    return gen_a, gen_b


def _ids(gen_dir: Path) -> set[str]:
    import json

    return {c["id"] for c in json.loads((gen_dir / "metadata.json").read_text())}


def test_a_search_held_across_a_flip_sees_one_generation(tmp_path):
    gen_a, gen_b = build_two_generations(tmp_path)
    ids_a, ids_b = _ids(gen_a), _ids(gen_b)
    assert ids_a != ids_b

    for iteration in range(20):
        # Start from A every time.
        layout.write_pointer(tmp_path / "data" / "corpora" / "alpha", gen_a.name)

        reader = make_index(tmp_path, tmp_path / "docs")
        reached = threading.Event()
        release = threading.Event()
        original = reader._load_generation

        # Bound explicitly: the closure is per iteration and the thread is
        # joined before the next one starts, but binding makes that obvious.
        def paused(gen_dir, *, _original=original, _reached=reached, _release=release):
            if not _reached.is_set():
                _reached.set()
                # Hold the load between its reads while the pointer flips.
                assert _release.wait(timeout=10)
            return _original(gen_dir)

        reader._load_generation = paused
        outcome = {}

        def run_search(*, _reader=reader, _outcome=outcome):
            _outcome["results"] = _reader.search(
                np.zeros(8, dtype=np.float32), top_k=10
            )

        thread = threading.Thread(target=run_search)
        thread.start()
        assert reached.wait(timeout=10), "the search never reached the load"

        layout.write_pointer(tmp_path / "data" / "corpora" / "alpha", gen_b.name)
        release.set()
        thread.join(timeout=30)
        assert not thread.is_alive()

        committed = {c.id for c in reader._chunks}
        # The pointer flipped while the first load was mid-read, so the loader
        # discarded that attempt and committed B. The assertion that matters is
        # that no mixture is ever possible; assert the flip was actually seen so
        # this cannot pass by never racing.
        assert committed in (ids_a, ids_b), (
            f"iteration {iteration}: committed chunks came from two generations"
        )
        assert committed == ids_b, (
            f"iteration {iteration}: the flip was not observed, so nothing raced"
        )
        returned = {
            r["chunk_id"].split(":", 1)[1] for r in outcome["results"]
        }
        assert returned <= committed, (
            f"iteration {iteration}: a result is not in the committed generation"
        )


def test_refresh_adopts_a_generation_published_by_another_process(small_indexed_corpus, tmp_path):
    """AC3's real shape: a CLI subprocess publishes, the live Searcher adopts."""
    searcher = small_indexed_corpus
    config = searcher.config

    docs = Path(config.corpora[0].path)
    (docs / "cross-process.md").write_text(
        "# Cross\n\n## Section\n\ncrossprocessword from a subprocess.\n",
        encoding="utf-8",
    )

    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "corpora": [
                    {
                        "name": "test-docs",
                        "path": str(docs),
                        "extensions": [".md"],
                    }
                ],
                "indexing": {"data_dir": str(config.indexing.data_dir)},
                "embedding": {
                    "model": config.embedding.model,
                    "dimensions": config.embedding.dimensions,
                    "cache_dir": config.embedding.cache_dir,
                },
            }
        ),
        encoding="utf-8",
    )
    env = dict(os.environ)
    inherited = env.get("PYTHONPATH")
    env["PYTHONPATH"] = f"{SRC}{os.pathsep}{inherited}" if inherited else str(SRC)

    run = subprocess.run(
        [sys.executable, "-m", "guaipeca", "--config", str(config_path), "index", "test-docs"],
        capture_output=True,
        text=True,
        env=env,
        timeout=900,
        check=False,
    )
    assert run.returncode == 0, run.stderr[-2000:]

    start = time.monotonic()
    result = searcher.search(
        "crossprocessword", corpora=["test-docs"], hybrid=True
    )
    elapsed = time.monotonic() - start

    assert "error" not in result, result
    assert result["results"], "the live searcher did not adopt the new generation"
    assert elapsed < 30
