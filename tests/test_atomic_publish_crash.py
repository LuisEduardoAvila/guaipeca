"""AC1 + AC5: killed-publish matrix (guaipeca#193, T13).

A publish is one ``os.replace`` of ``current.json``. Killing the builder at any
step of assembling the staging folder must therefore leave the *previous*
generation live, complete and loadable, with its own BM25 — never a mixed set,
never ``metadata: []``, never a hybrid search that silently loses its sparse
half.

Each kill point is a subprocess that calls ``os._exit(9)`` at that step, so the
crash is abrupt (no exception handler, no atexit, no cleanup).
"""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from guaipeca import layout

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC = PROJECT_ROOT / "src"

CHILD = textwrap.dedent(
    '''
    import os, sys
    sys.path.insert(0, {src!r})
    import numpy as np
    from guaipeca import layout
    from guaipeca import index as index_module
    from guaipeca.config import ChunkingConfig, CorpusConfig, IndexingConfig
    from guaipeca.index import CorpusIndex

    class E:
        dimensions = 8
        model_name = "stub"
        preprocess = False
        def embed(self, texts):
            return np.zeros((len(texts), 8), dtype=np.float32)
        def embed_query(self, text):
            return np.zeros(8, dtype=np.float32)
        def clear_cache(self):
            pass

    idx = CorpusIndex(
        corpus=CorpusConfig(name="alpha", path={docs!r}, extensions=[".md"]),
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir={data!r}),
        embedding_service=E(),
    )

    point = {point!r}

    if point == "before_pointer":
        real_write = layout.write_pointer
        def die(*a, **k):
            os._exit(9)
        layout.write_pointer = die
    elif point == "after_faiss":
        real = CorpusIndex._atomic_write_faiss
        def die(faiss_index, path):
            real(faiss_index, path)
            os._exit(9)
        CorpusIndex._atomic_write_faiss = staticmethod(die)
    elif point == "after_hashes":
        real_json = CorpusIndex._atomic_write_json
        def die(path, payload):
            real_json(path, payload)
            if os.path.basename(str(path)) == "file_hashes.json":
                os._exit(9)
        CorpusIndex._atomic_write_json = staticmethod(die)
    elif point == "after_bm25":
        real_bm25 = CorpusIndex._save_bm25
        def die(self):
            real_bm25(self)
            os._exit(9)
        CorpusIndex._save_bm25 = die
    else:
        raise SystemExit(3)

    result = idx.index(force=True)
    print("NOT KILLED", result)
    '''
)


class StubEmbedder:
    dimensions = 8
    model_name = "stub"
    preprocess = False

    def embed(self, texts):
        import numpy as np

        return np.zeros((len(texts), 8), dtype=np.float32)

    def embed_query(self, text):
        import numpy as np

        return np.zeros(8, dtype=np.float32)

    def clear_cache(self):
        pass


def make_index(tmp_path, docs, data):
    from guaipeca.config import ChunkingConfig, CorpusConfig, IndexingConfig
    from guaipeca.index import CorpusIndex

    return CorpusIndex(
        corpus=CorpusConfig(name="alpha", path=str(docs), extensions=[".md"]),
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(data)),
        embedding_service=StubEmbedder(),
    )


def prepare(tmp_path):
    """One published generation, then a second document to build."""
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a.md").write_text("# A\n\nalpha zebra content\n", encoding="utf-8")
    data = tmp_path / "data"

    first = make_index(tmp_path, docs, data)
    first.index(force=True)
    pointer_before = (data / "corpora" / "alpha" / "current.json").read_bytes()
    live_before = layout.read_pointer(data / "corpora" / "alpha")

    (docs / "b.md").write_text("# B\n\nbeta second document\n", encoding="utf-8")
    return docs, data, pointer_before, live_before


KILL_POINTS = ["after_faiss", "after_hashes", "after_bm25", "before_pointer"]


@pytest.mark.parametrize("point", KILL_POINTS)
def test_a_killed_publish_leaves_the_previous_generation_live(tmp_path, point):
    docs, data, pointer_before, live_before = prepare(tmp_path)

    script = CHILD.format(src=str(SRC), docs=str(docs), data=str(data), point=point)
    child = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=300,
        check=False,
    )
    assert child.returncode == -9 or child.returncode == 9, (
        point, child.returncode, child.stdout[-500:], child.stderr[-500:],
    )

    corpus_dir = data / "corpora" / "alpha"
    # 1. the pointer still names the previous generation
    assert (corpus_dir / "current.json").read_bytes() == pointer_before
    assert layout.read_pointer(corpus_dir) == live_before

    # 2. that generation loads with its own artefacts agreeing
    live = corpus_dir / live_before
    metadata = json.loads((live / "metadata.json").read_text())
    assert metadata, "metadata is empty after a killed publish"

    reader = make_index(tmp_path, docs, data)
    reader._load()
    assert len(reader._chunks) == len(metadata)
    assert reader._faiss_index.ntotal == len(metadata)

    # 3. no metadata-ahead-of-FAISS state is observable
    assert reader._faiss_index.ntotal > 0

    # 4. the hybrid path did not lose BM25: the previous generation's sparse
    #    index is present and answers.
    assert reader.has_bm25_index is True
    assert reader.search_bm25("zebra", top_k=5), "BM25 lost by a killed publish"


@pytest.mark.parametrize("point", KILL_POINTS)
def test_the_abandoned_staging_folder_is_cleaned_by_the_next_build(tmp_path, point):
    docs, data, _, _ = prepare(tmp_path)

    script = CHILD.format(src=str(SRC), docs=str(docs), data=str(data), point=point)
    subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=300,
        check=False,
    )

    corpus_dir = data / "corpora" / "alpha"

    if point == "before_pointer":
        # The folder was already renamed to its final name, so the leftover is
        # an *unpublished* generation rather than a staging folder. It is just
        # as unreachable (nothing names it) and the next build's prune removes
        # it.
        unpublished = [
            p for p in layout.list_generations(corpus_dir)
            if p.name != layout.read_pointer(corpus_dir)
        ]
        assert unpublished, "the kill left neither a staging folder nor an orphan"
    else:
        assert list(corpus_dir.glob(layout.STAGING_PREFIX + "*")), (
            f"the kill at {point} left no staging folder; nothing to clean"
        )

    result = make_index(tmp_path, docs, data).index(force=True)
    assert "error" not in result, result

    assert not list(corpus_dir.glob(layout.STAGING_PREFIX + "*"))
    assert len(layout.list_generations(corpus_dir)) <= 2


def test_the_matrix(tmp_path):
    """One table: kill point -> pointer target, old gen loadable, hybrid, cleaned."""
    rows = []
    for point in KILL_POINTS:
        case = tmp_path / point
        case.mkdir()
        prepared = prepare(case)
        docs, data, live_before = prepared[0], prepared[1], prepared[3]
        script = CHILD.format(src=str(SRC), docs=str(docs), data=str(data), point=point)
        subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=300,
        check=False,
    )

        corpus_dir = data / "corpora" / "alpha"
        target = layout.read_pointer(corpus_dir)
        reader = make_index(case, docs, data)
        reader._load()
        loadable = len(reader._chunks) > 0 and reader._faiss_index.ntotal > 0
        hybrid = bool(reader.search_bm25("zebra", top_k=5))
        staged = bool(list(corpus_dir.glob(layout.STAGING_PREFIX + "*"))) or bool(
            [p for p in layout.list_generations(corpus_dir)
             if p.name != layout.read_pointer(corpus_dir)]
        )
        make_index(case, docs, data).index(force=True)
        cleaned = not list(corpus_dir.glob(layout.STAGING_PREFIX + "*"))

        rows.append((point, target == live_before, loadable, hybrid, staged, cleaned))

    print("\nkill_point | pointer=old | old-gen loadable | hybrid result | leftover | cleaned")
    for row in rows:
        line = " | ".join(str(cell) for cell in row)
        print(line)
        assert row[1:] == (True, True, True, True, True), row
