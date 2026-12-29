"""C4, the no-target half: the 19-cell parity matrix.

``tests/fixtures/search_baseline_e51e91c_matrix.json`` was captured by the
**base revision's** code (``e1e75f5``) in a detached worktree, from the same
fixture corpora at the same repo-relative paths.  Its default cell reproduces
``tests/fixtures/search_baseline_e51e91c.json`` exactly, which is the
cross-check that the wider capture measures the behaviour the repository
already trusts; that one-cell fixture is cell 1, not the oracle.

What this asserts: a call with neither ``targets`` nor ``domains`` returns the
same rows, in the same order, with the same scores to the float32 tolerance
below, and the same envelope, on every one of the eighteen arguments the pin
accepts.  The only permitted difference is the additive row delta §5.5
mandates (``target_id``, ``domains``, and the conditional ``domain_match``),
which is stripped before comparison — that is why this test can be written
before the change and stays green after it.

Float-valued keys are compared within ``_FLOAT_TOLERANCE_ULP`` (24) float32 ULP
of the recorded value, not exactly.  The multiple is measured for this
fixture, not derived from the pipeline's arithmetic: one raw ULP moves a
compared score by at most 10.477 ULP over the matrix's replayed rows, and the
recorded CI failure is 1.11 raw ULP, so a correct rule needs more than 11.6.
It costs a detection floor of about 7.2e-07 absolute (2.80e-06 relative) at
0.255: a value regression smaller than that is indistinguishable from
reduction-order noise.  Row order, the row key set and the envelope stay exact
and are the regression guard; the tolerance only pins values.  Re-measure the
multiple if the fixture, the corpus set or the fusion config changes.

The matrix is valid only with ``cwd`` = the repository root and the
repo-relative corpus strings recorded in its provenance: a chunk id hashes the
source path **string**.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np
import pytest

from guaipeca.config import (
    ChunkingConfig,
    CorpusConfig,
    GuaipecaConfig,
    IndexingConfig,
)
from guaipeca.converter import Converter
from guaipeca.embedding import EmbeddingService
from guaipeca.search import Searcher

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MATRIX_PATH = (
    PROJECT_ROOT / "tests" / "fixtures" / "search_baseline_e51e91c_matrix.json"
)

# The additive row delta (note §5.5:531-532). ``domain_match`` is conditional,
# so it is stripped as well: an unscoped call must never carry it.
ADDITIVE_ROW_KEYS = {"target_id", "domains", "domain_match"}

# 24 float32 ULP at the compared value.  Measured, not derived: a single raw
# ULP moves one compared score by at most 10.477 ULP over this matrix's
# replayed rows (cell `max_distance=0.760417`, call 0,
# `alpha:ade3097d28c2540d`), and the one recorded failure is 1.11 raw ULP, so
# a correct rule needs more than 11.6.  24 keeps the positive control at 0.65
# of the tolerance and the 32-ULP negative control at 1.33x it.  Sufficient for
# *this* fixture, measured; re-measure if the fixture, the corpus set or the
# fusion config changes.
_FLOAT_TOLERANCE_ULP = 24


def _float_tolerance(want: float) -> float:
    """Absolute float32 tolerance at ``want``'s own magnitude.

    ``abs`` is required: ``np.spacing`` of a negative float32 is negative, and
    the fixture carries one negative compared value (``raw_score``
    ``-0.05775574594736099``, ``defaults`` call 2 row 5).
    """
    return _FLOAT_TOLERANCE_ULP * float(np.spacing(np.float32(abs(want))))


@pytest.fixture(scope="module")
def embedder():
    return EmbeddingService(
        model_name="all-MiniLM-L6-v2",
        cache_dir=os.path.expanduser("~/.guaipeca/models"),
        dimensions=384,
    )


def _matrix() -> dict:
    return json.loads(MATRIX_PATH.read_text(encoding="utf-8"))


def _build(tmp_path, monkeypatch, embedder, matrix) -> Searcher:
    monkeypatch.chdir(PROJECT_ROOT)
    config = GuaipecaConfig(
        corpora=[
            CorpusConfig(name=name, path=path, extensions=[".md"])
            for name, path in matrix["provenance"]["corpora"].items()
        ],
        chunking=ChunkingConfig(),
        indexing=IndexingConfig(data_dir=str(tmp_path / "data")),
        config_path=str(PROJECT_ROOT / "guaipeca.yaml"),
    )
    searcher = Searcher(
        config, embedding_service=embedder, converter=Converter()
    )
    for name in matrix["provenance"]["corpora"]:
        searcher.index_corpus(name)
    return searcher


def _assert_same_value(cell_id: str, key: str, got, want) -> None:
    if isinstance(want, float):
        tolerance = _float_tolerance(want)
        assert abs(got - want) <= tolerance, (cell_id, key, got, want, tolerance)
    else:
        assert got == want, (cell_id, key, got, want)


def _assert_row(cell_id: str, got: dict, want: dict) -> None:
    stripped = {k: v for k, v in got.items() if k not in ADDITIVE_ROW_KEYS}
    assert set(stripped) == set(want), (cell_id, sorted(stripped), sorted(want))
    for key, expected in want.items():
        _assert_same_value(cell_id, key, stripped[key], expected)


def test_no_target_call_is_unchanged_on_every_cell(tmp_path, monkeypatch, embedder):
    matrix = _matrix()
    searcher = _build(tmp_path, monkeypatch, embedder, matrix)

    checked = 0
    for cell in matrix["cells"]:
        kwargs = cell["call"]["kwargs"]
        for entry in cell["calls"]:
            result = searcher.search(entry["query"], **kwargs)
            envelope = dict(result)
            rows = envelope.pop("results")
            assert set(envelope) == set(entry["envelope"]), cell["id"]
            for key in entry["envelope"]:
                _assert_same_value(cell["id"], key, envelope[key], entry["envelope"][key])
            assert len(rows) == len(entry["rows"]), cell["id"]
            for got, want in zip(rows, entry["rows"]):
                _assert_row(cell["id"], got, want)
            checked += 1
    print("cells replayed:", checked)
    assert checked == 21  # 19 cells; the defaults cell carries three queries


def test_the_legacy_corpus_error_keeps_its_shape(tmp_path, monkeypatch, embedder):
    """An unknown corpus is the one failure that predates the design (§5.6)."""
    matrix = _matrix()
    cell = next(c for c in matrix["cells"] if c["id"] == "corpora=[unknown]")
    expected = cell["calls"][0]["envelope"]
    assert expected["error"] == "corpus not found: unknown"
    assert "error_code" not in expected
    assert "error_details" not in expected

    searcher = _build(tmp_path, monkeypatch, embedder, matrix)
    result = searcher.search(cell["calls"][0]["query"], **cell["call"]["kwargs"])
    assert result["error"] == "corpus not found: unknown"
    assert "error_code" not in result
    assert "error_details" not in result


def test_the_defaults_cell_equals_the_trusted_single_cell_fixture():
    """Cell 1 of the matrix is the pinned 3x6x3 fixture, byte for byte.

    The matrix is the oracle; this keeps it anchored to the capture the
    repository already trusts, on ``chunk_id``/``score``/``source_path`` and
    order, for all three queries.
    """
    matrix = _matrix()
    trusted = json.loads(
        (PROJECT_ROOT / "tests" / "fixtures" / "search_baseline_e51e91c.json")
        .read_text(encoding="utf-8")
    )
    cell = next(c for c in matrix["cells"] if c["id"] == "defaults")
    by_query = {entry["query"]: entry for entry in cell["calls"]}
    assert set(by_query) == set(trusted)
    for query, expected in trusted.items():
        rows = by_query[query]["rows"]
        assert [r["chunk_id"] for r in rows] == [r["chunk_id"] for r in expected]
        for row, item in zip(rows, expected):
            assert row["source_path"] == item["source_path"]
            assert abs(row["score"] - item["score"]) <= 1e-9
