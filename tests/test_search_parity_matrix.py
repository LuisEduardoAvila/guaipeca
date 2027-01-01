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

Float-valued keys are compared within ``_FLOAT_TOLERANCE_ULP`` (12) float32 ULP
of the recorded value, not exactly.  The multiple is derived for this fixture,
not from the pipeline's arithmetic: within one result list a raw ULP moves a
compared score by ``alpha * spacing32(raw) / (rng * spacing32(score))``, whose
maximum over the matrix's interior fused rows is 2.6192 ULP of the compared
score (cell ``max_distance=0.760417``, call 0, ``alpha:79e476546ff68b37``).
That bound is measured, not just derived: shifting that row's dense
``raw_score`` by exactly one float32 ULP moves its ``score`` by 2.6192 of its
own ULP, and ``12`` sits at 4.58x over it.
The recorded CI failure is 1.126 ULP of the compared score -- inverting that
call's fusion puts it at 1.11 ULP of the ``0.5717`` ``raw_score`` beneath it --
not 1.11 raw ULP of score.  A perturbation of ``search.fusion_alpha`` by 1e-7
moves the largest compared score by 4.55 ULP.
The comparison is ``<=`` on purpose: a shift of exactly
``12 * spacing32(want)`` is accepted, while the first rejected fixture shift
is that band plus one float64 ULP, so in whole-float32-ULP steps the guard's
resolution is 13 ULP.  A ``<`` band would silently be 11 ULP wide while the
constant says 12.
It costs a detection floor of about 3.6e-07 absolute (1.40e-06 relative) at
0.255: a value regression smaller than that is indistinguishable from
reduction-order noise.  Row order, the row key set and the envelope stay exact
and are the regression guard; the tolerance only pins values.
``test_a_reordered_result_list_reds_the_row_replay`` exercises that guard: it
permutes one cell's live rows in memory without moving a value, and
``test_no_target_call_is_unchanged_on_every_cell`` reds on ``chunk_id`` -- the
test has no sequence comparison of its own; it pairs live rows with fixture
rows positionally, ``for got, want in zip(rows, entry["rows"])``.  Re-derive
the multiple if the fixture, the corpus set or the fusion config changes.

The matrix is valid only with ``cwd`` = the repository root and the
repo-relative corpus strings recorded in its provenance: a chunk id hashes the
source path **string**.
"""

from __future__ import annotations

import ast
import hashlib
import itertools
import json
import os
import sys
import traceback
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

# 12 float32 ULP at the compared value.  A raw ULP of an interior dense row
# moves that row's score by `alpha * spacing32(raw) / (rng * spacing32(score))`,
# and the maximum over this matrix's interior fused rows is 2.6192 ULP (cell
# `max_distance=0.760417`, call 0, `alpha:79e476546ff68b37`).  That number is
# measured, not just derived: shifting that row's dense raw by exactly one
# float32 ULP through the real `_rrf_fuse` moves its score by 2.6192 of its own
# ULP, so 12 sits at 4.58x over it.  12 keeps the alpha control at 0.38 of the
# tolerance and the 32-ULP negative control at 2.67x it.  Sufficient for *this*
# fixture; re-derive if the fixture, the corpus set or the fusion config
# changes.
_FLOAT_TOLERANCE_ULP = 12


def _float_tolerance(want: float) -> float:
    """Absolute float32 tolerance at ``want``'s own magnitude.

    ``abs`` is required: ``np.spacing`` of a negative float32 is negative, and
    the fixture carries one negative compared value (``raw_score``
    ``-0.05775574594736099``, ``defaults`` call 2 row 5).

    Known limit: ``np.spacing(np.float32(0.0))`` is the smallest denormal, so
    ``_float_tolerance(0.0)`` is ``1.68e-44`` -- effectively exact equality.
    No compared value in this fixture is zero, so the collapse is latent, not
    triggered; a future fixture with a legitimate ``0.0`` would need the rule
    revisited.

    Binade edge: within half a float32 ULP of a power of two the band doubles
    and is non-monotone in ``want`` (``np.spacing`` returns the next binade's
    spacing for a value that rounds up across the boundary); latent here (0
    of 320 values change binade) and conservative when it fires.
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


def _matrix_digest() -> str:
    """sha256 of the fixture on disk, for a within-test before/after only."""
    return hashlib.sha256(MATRIX_PATH.read_bytes()).hexdigest()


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


# ``search.fusion_alpha`` is a coefficient *outside* ``_normalize``, so a
# shift of it reaches every ``score`` that ``_rrf_fuse`` builds.  A common
# query- or vector-scale shift cancels in the min-max normalisation and does
# not; one coefficient in one direction is the perturbation this fixture
# admits.
_ALPHA_SHIFT = 1e-7

# The matrix's only exact adjacent ``score`` tie -- ``alpha:328af33c515f73c3``
# and ``beta:ea1453a52677778e``, both ``0.6229508196721312``.  Its order is
# asserted by the fixture replay, not by the perturbation: an exact
# ``chunk_id`` comparison is outside the float branch, and this control must
# not stake the run on a float tie.
_TIE_CELL = "corpora=[alpha,beta]"
_TARGET_CELL = "max_distance=0.760417"
_TARGET_ROW = "alpha:79e476546ff68b37"  # interior row: raw and alpha both reach it
_RANK_ONLY_ROW = "alpha:ade3097d28c2540d"  # list minimum: its score is rank-only


def _ulp_movement(got: float, want: float) -> float:
    """Signed float32 ULP distance from ``want`` to ``got``."""
    return (got - want) / float(np.spacing(np.float32(abs(want))))


def test_a_fusion_alpha_perturbation_inside_the_tolerance(
    tmp_path, monkeypatch, embedder
):
    """A +1e-7 shift of ``search.fusion_alpha`` moves scores the rule absorbs.

    ``fusion_alpha`` enters a fused score as a coefficient, not as an input
    whose common scale cancels in ``_normalize``, so this perturbation reaches
    the compared keys through ``_normalize`` and ``_rrf_fuse`` on the real
    ``Searcher``.  One index and one process: the plain and injected passes
    differ only by the coefficient, and it is restored in a ``finally``.

    Row order and every non-float value must stay exact (A1, A2); the
    perturbation is the coefficient only, so ``raw_score`` and ``distance``
    cannot move (A6); the injected pass still satisfies the fixture's
    tolerance rule at every compared float (A3); the interior target row
    moves by ``3.0``-``0.8*m`` ULP (A4); the rank-only row, whose ``score`` is
    an exact ratio of small integers, moves down by at most ``2`` ULP (A5);
    and the shift reaches at least ``80`` of the ``85`` compared scores (A7).
    Non-vacuity is asserted on the same numbers the flat ``1e-9`` gate used:
    the largest movement must exceed it (PC-3).

    ``_TIE_CELL`` does not carry the order assertion.  It holds the matrix's
    only exact adjacent ``score`` tie, and that equality is an exact
    ``chunk_id`` comparison outside the float branch: a control that staked
    the run on it would be diagnosing its own harness, not the tolerance
    rule.  The rule is not widened for it -- the parity test still replays
    the cell unchanged -- and the other 20 calls carry the order assertion.
    """
    matrix = _matrix()
    searcher = _build(tmp_path, monkeypatch, embedder, matrix)
    calls = [
        (cell["id"], cell["call"]["kwargs"], entry)
        for cell in matrix["cells"]
        for entry in cell["calls"]
    ]
    assert _TIE_CELL in {cell_id for cell_id, _, _ in calls}, _TIE_CELL

    def identity(row: dict):
        key = row.get("chunk_id") or row.get("section_id") or row.get("source_path")
        assert key, sorted(row)
        return key

    def rows_by_identity(results: list[dict]) -> dict:
        mapping: dict = {}
        for row in results:
            key = identity(row)
            assert key not in mapping, key
            mapping[key] = row
        return mapping

    def replay() -> list[dict]:
        return [
            searcher.search(entry["query"], **kwargs)
            for _, kwargs, entry in calls
        ]

    plain = replay()
    baseline_alpha = searcher.config.search.fusion_alpha
    searcher.config.search.fusion_alpha = baseline_alpha + _ALPHA_SHIFT
    try:
        injected = replay()
    finally:
        searcher.config.search.fusion_alpha = baseline_alpha

    # A1: no row moves position on any call whose order is in scope.
    for (cell_id, _, _), before, after in zip(calls, plain, injected):
        if cell_id == _TIE_CELL:
            continue
        assert [identity(r) for r in after["results"]] == [
            identity(r) for r in before["results"]
        ], (cell_id, [identity(r) for r in after["results"]])

    # A2: every non-float row value and every envelope key is bit-identical.
    for (cell_id, _, _), before, after in zip(calls, plain, injected):
        before_envelope, after_envelope = dict(before), dict(after)
        before_rows = before_envelope.pop("results")
        after_rows = after_envelope.pop("results")
        assert after_envelope == before_envelope, (
            cell_id,
            after_envelope,
            before_envelope,
        )
        assert len(after_rows) == len(before_rows), cell_id
        for before_row, after_row in zip(before_rows, after_rows):
            assert set(after_row) == set(before_row), (cell_id, sorted(after_row))
            for key, value in before_row.items():
                if isinstance(value, float):
                    continue
                assert after_row[key] == value, (cell_id, key)

    # A3: the injected pass still passes the rule against the fixture.
    for (cell_id, _, entry), got in zip(calls, injected):
        got_rows = rows_by_identity(got["results"])
        assert set(got_rows) == {identity(r) for r in entry["rows"]}, cell_id
        for want_row in entry["rows"]:
            got_row = got_rows[identity(want_row)]
            for key, expected in want_row.items():
                if isinstance(expected, float):
                    _assert_same_value(cell_id, key, got_row[key], expected)

    # A4/A5: the row the shift must reach, and the row it must not.
    target = next(
        index
        for index, (cell_id, _, _) in enumerate(calls)
        if cell_id == _TARGET_CELL
    )
    plain_rows = rows_by_identity(plain[target]["results"])
    injected_rows = rows_by_identity(injected[target]["results"])
    target_delta = _ulp_movement(
        injected_rows[_TARGET_ROW]["score"], plain_rows[_TARGET_ROW]["score"]
    )
    rank_only_delta = _ulp_movement(
        injected_rows[_RANK_ONLY_ROW]["score"], plain_rows[_RANK_ONLY_ROW]["score"]
    )
    assert 3.0 <= target_delta <= 0.8 * _FLOAT_TOLERANCE_ULP, (
        _TARGET_ROW,
        target_delta,
        0.8 * _FLOAT_TOLERANCE_ULP,
    )
    assert -2.0 <= rank_only_delta < 0.0, (_RANK_ONLY_ROW, rank_only_delta)

    # A6: the coefficient reaches score and nothing else.
    for (cell_id, _, _), before, after in zip(calls, plain, injected):
        before_rows = rows_by_identity(before["results"])
        after_rows = rows_by_identity(after["results"])
        assert set(after_rows) == set(before_rows), cell_id
        for key, before_row in before_rows.items():
            for field in ("raw_score", "distance"):
                if field in before_row:
                    assert after_rows[key][field] == before_row[field], (
                        cell_id,
                        key,
                        field,
                    )

    # A7: the shift reaches the fused scores, not a corner of the matrix.
    compared = moved = 0
    for (_, kwargs, _), before, after in zip(calls, plain, injected):
        if kwargs.get("hybrid") is False:
            continue
        before_rows = rows_by_identity(before["results"])
        after_rows = rows_by_identity(after["results"])
        for key, before_row in before_rows.items():
            compared += 1
            if after_rows[key]["score"] != before_row["score"]:
                moved += 1
    assert compared == 85, compared
    assert moved >= 80, (moved, compared)

    # PC-3: the same injected pass reds the flat 1e-9 gate it replaces.
    worst_delta, worst_at = 0.0, None
    for (cell_id, _, entry), got in zip(calls, injected):
        got_rows = rows_by_identity(got["results"])
        for want_row in entry["rows"]:
            got_row = got_rows[identity(want_row)]
            for key, expected in want_row.items():
                if isinstance(expected, float):
                    delta = abs(got_row[key] - expected)
                    if delta > worst_delta:
                        worst_delta = delta
                        worst_at = (cell_id, identity(want_row), key)
    assert worst_delta > 1e-9, (worst_delta, worst_at)


def test_a_single_raw_ulp_perturbation_inside_the_tolerance(
    tmp_path, monkeypatch, embedder
):
    """One float32 ULP of one dense ``raw_score`` moves the score 2.62 ULP.

    The recorded failure is a last-bit difference in a dense ``raw_score``
    (``embedding -> faiss -> float(score)``), so this is the only control in
    the suite that perturbs a raw before fusion -- one stage downstream of
    the embedder, so it reproduces the mechanism's effect on ``raw_score``,
    not the embedder's own reduction order.  The wrapper below bumps one
    dense input to ``_rrf_fuse`` by exactly one float32 ULP and the real
    ``Searcher`` does everything else.  A plain pass and the injected pass
    differ only in that one raw.  The target's ``score`` moves 2.62 of its
    own ULP (measured 2.6192, the maximum over this matrix's interior fused
    rows), which is 0.218 of the 12-ULP band, so ``m = 12`` absorbs the
    mechanism with 4.58x headroom; order must not change, and no other row
    may move.

    The alpha control stays alongside this one: that is an amplitude bound at
    4.55 ULP, this reproduces the mechanism at 2.62 ULP, and at 0.218 of the
    band the headroom admits only ``m`` in ``{11, 12, 13}`` -- it reds at
    ``m = 3`` (measured 0.873), ``m = 10`` (0.262) and ``m = 14`` (0.187),
    so this control does distinguish 3 from 12, and the 4.58x headroom above,
    not this band, fixes the constant at 12 within the three.  Re-derive
    ``2.6192`` and this paragraph's ratios and pin if the fixture, the corpus
    set or the fusion config changes.
    """
    matrix = _matrix()
    searcher = _build(tmp_path, monkeypatch, embedder, matrix)
    cell = next(c for c in matrix["cells"] if c["id"] == _TARGET_CELL)
    assert cell["call"]["kwargs"].get("corpora") == ["alpha"], cell["call"]["kwargs"]
    entry = cell["calls"][0]

    plain = searcher.search(entry["query"], **cell["call"]["kwargs"])
    plain_rows = {row["chunk_id"]: row for row in plain["results"]}
    assert _TARGET_ROW in plain_rows, sorted(plain_rows)

    original_fuse = searcher._rrf_fuse
    bumped: dict = {}

    def bump_one_raw_ulp(dense_results, sparse_results, *args, **kwargs):
        for row in dense_results:
            if row.get("chunk_id") == _TARGET_ROW:
                before = row["raw_score"]
                after = float(np.nextafter(np.float32(before), np.float32(np.inf)))
                bumped["before"], bumped["after"] = before, after
                row["raw_score"] = after
                break
        else:
            raise AssertionError("target row not in the dense results")
        return original_fuse(dense_results, sparse_results, *args, **kwargs)

    monkeypatch.setattr(searcher, "_rrf_fuse", bump_one_raw_ulp)
    injected = searcher.search(entry["query"], **cell["call"]["kwargs"])

    # The wrapper bit: exactly one float32 ULP of that row's dense raw.
    raw_ulp = (bumped["after"] - bumped["before"]) / float(
        np.spacing(np.float32(abs(bumped["before"])))
    )
    assert raw_ulp == 1.0, raw_ulp
    injected_rows = {row["chunk_id"]: row for row in injected["results"]}

    # The score moves 2.62 of its own ULP.
    movement = _ulp_movement(
        injected_rows[_TARGET_ROW]["score"], plain_rows[_TARGET_ROW]["score"]
    )
    assert 2.5 <= movement <= 2.75, movement
    want_row = next(r for r in entry["rows"] if r["chunk_id"] == _TARGET_ROW)
    tolerance = _float_tolerance(want_row["score"])
    delta = abs(injected_rows[_TARGET_ROW]["score"] - want_row["score"])
    assert delta <= tolerance, (delta, tolerance)
    # A constant pin, not a run measurement: both sides are run-relative and
    # the fixture cancels, so this admits only `m` in {11, 12, 13}.
    headroom = movement / _FLOAT_TOLERANCE_ULP
    assert 0.20 <= headroom <= 0.24, headroom

    # A last-bit raw change is not allowed to reorder or to move anything else:
    # the row is interior, so the list's lo/hi, the other scores and this row's
    # distance are untouched.
    assert [row["chunk_id"] for row in injected["results"]] == [
        row["chunk_id"] for row in plain["results"]
    ]
    for chunk_id, row in plain_rows.items():
        if chunk_id != _TARGET_ROW:
            assert injected_rows[chunk_id]["score"] == row["score"], chunk_id
    assert injected_rows[_TARGET_ROW]["distance"] == plain_rows[_TARGET_ROW]["distance"]
    assert injected_rows[_TARGET_ROW]["raw_score"] == bumped["after"]


def test_a_reordered_result_list_reds_the_row_replay(tmp_path, monkeypatch, embedder):
    """A value-neutral permutation of one cell's rows reds the row replay.

    The two control tests in this file both perturb a *value* -- a coefficient
    and a raw float32 ULP -- and both require row order to stay unchanged, so
    neither exercises the guarantee the module docstring claims.  This control
    perturbs a *position* and nothing else: it permutes the live result list of
    the ``top_k=3`` cell in memory, after the sort, and leaves every row, every
    value and the fixture untouched.

    The red surfaces in ``test_no_target_call_is_unchanged_on_every_cell``,
    which has no sequence comparison: it pairs live rows with fixture rows
    positionally -- ``for got, want in zip(rows, entry["rows"])`` -- so a
    permutation misaligns the pairing and ``_assert_row`` reds on
    ``chunk_id``, the fixture row's first key.  It is a ``chunk_id`` mismatch
    produced by the positional pairing, not a ``score`` difference and not the
    tolerance branch: the tolerance branch raises a 5-element tuple, and the
    red asserted here is the 4-element one.

    ``corpora=[alpha,beta]`` is deliberately not the target.  That cell holds
    the matrix's only exact adjacent ``score`` tie, so a swap there would be
    value-neutral *because of float equality* -- the very tie the file's rule
    refuses to adjudicate -- and a red there would have this control
    diagnosing its own harness.  The target cell's scores are strictly
    descending and distinct, asserted below, so its rows are value-neutral
    because each row carries its own values, not because two scores are equal.

    The fixture is proven untouched, not assumed: the matrix fixture's sha256
    is recorded before the injection is installed and again after the red, both
    digests are printed, and the two must be equal.

    Cost: one index build, one single-cell plain call for the value baseline,
    and the replay up to the target cell (at most its 21 calls, since the red
    aborts the loop) -- not a second full matrix.
    """
    matrix = _matrix()
    cell = next(c for c in matrix["cells"] if c["id"] == "top_k=3")
    kwargs = cell["call"]["kwargs"]
    entry = cell["calls"][0]
    fixture_ids = [row["chunk_id"] for row in entry["rows"]]
    fixture_scores = [row["score"] for row in entry["rows"]]

    # The tie cell is not the target, and no exact tie can participate here:
    # the scores are strictly descending and therefore distinct.
    assert cell["id"] != _TIE_CELL, cell["id"]
    assert len(entry["rows"]) == 3, len(entry["rows"])
    assert all(a > b for a, b in itertools.pairwise(fixture_scores)), fixture_scores
    assert len(set(fixture_scores)) == len(fixture_scores), fixture_scores

    # The scoping premise: these kwargs identify exactly one of the 21 calls.
    assert kwargs == {"top_k": 3, "corpora": ["alpha"]}, kwargs
    calls_in_order = [
        (c["id"], c["call"]["kwargs"])
        for c in matrix["cells"]
        for _ in c["calls"]
    ]
    assert len(calls_in_order) == 21, len(calls_in_order)
    target_ordinal = calls_in_order.index((cell["id"], kwargs))
    assert (
        sum(
            1
            for c in matrix["cells"]
            for _ in c["calls"]
            if c["call"]["kwargs"] == kwargs
        )
        == 1
    ), kwargs

    searcher = _build(tmp_path, monkeypatch, embedder, matrix)
    plain = searcher.search(entry["query"], **kwargs)
    baseline = {row["chunk_id"]: row for row in plain["results"]}
    assert sorted(baseline) == sorted(fixture_ids), sorted(baseline)

    original_search = searcher.search
    modified: list[str] = []
    served = 0

    def permuted_search(query, **call_kwargs):
        nonlocal served
        served += 1
        result = original_search(query, **call_kwargs)
        if call_kwargs != kwargs:
            return result

        rows = result["results"]
        before_ids = [row["chunk_id"] for row in rows]
        # Moved, not changed, asserted at the injection point: the multiset is
        # the fixture's, the plain pass already matched the fixture's sequence,
        # and every value is bit-identical to the plain pass (``float.hex`` is
        # the exact binary64 value, so ``-0.0``/``0.0`` cannot pass unnoticed).
        assert sorted(before_ids) == sorted(fixture_ids), (before_ids, fixture_ids)
        assert before_ids == fixture_ids, before_ids
        for row in rows:
            live = baseline[row["chunk_id"]]
            assert row["score"].hex() == live["score"].hex(), row["chunk_id"]
            assert row["raw_score"].hex() == live["raw_score"].hex(), row["chunk_id"]

        result["results"] = rows[1:] + rows[:1]
        after_ids = [row["chunk_id"] for row in result["results"]]
        assert after_ids != before_ids, after_ids
        assert sorted(after_ids) == sorted(fixture_ids), (after_ids, fixture_ids)
        modified.append(cell["id"])
        return result

    digest_before = _matrix_digest()
    print("fixture digest before the injection:", digest_before)

    monkeypatch.setattr(searcher, "search", permuted_search)
    monkeypatch.setattr(sys.modules[__name__], "_build", lambda *args, **kw: searcher)

    red = None
    try:
        test_no_target_call_is_unchanged_on_every_cell(tmp_path, monkeypatch, embedder)
    except AssertionError as caught:
        red = caught
    finally:
        digest_after = _matrix_digest()
        print("fixture digest after the red:", digest_after)

    # Both proofs are judged before either is reported, so a missing red cannot
    # hide a changed fixture and a changed fixture cannot hide a missing red.
    # The messages differ, so a failure names which of the two gave way.
    changed = digest_after != digest_before
    missed = red is None
    assert not changed, ("fixture changed", digest_before, digest_after)
    assert not missed, "the expected red did not happen"

    # Exactly one call was permuted, it was the target cell's, and the replay
    # stopped there: the red aborts the loop, so an earlier or later red cannot
    # explain the call count.
    assert served == target_ordinal + 1, (served, target_ordinal)
    assert modified == ["top_k=3"], modified

    # The red is the non-float branch's 4-element tuple at the target cell's
    # ``chunk_id``: not the 5-element tolerance tuple.  Assertion rewriting
    # renders the custom message, so ``args[0]`` is that tuple's repr as a
    # string in the default mode and the tuple itself under ``--assert=plain``;
    # both are normalised here before the arity is asserted.
    raised = red
    message = raised.args[0]
    rendered = (
        message
        if isinstance(message, tuple)
        else ast.literal_eval(str(message).splitlines()[0])
    )
    assert isinstance(rendered, tuple), (type(rendered), rendered)
    assert len(rendered) == 4, (len(rendered), rendered)
    assert rendered[0] == "top_k=3", rendered
    assert rendered[1] == "chunk_id", rendered
    assert rendered[2] == fixture_ids[1], rendered
    assert rendered[3] == fixture_ids[0], rendered

    # The red came from the shipped test's own frame, not a copy of its loop.
    frames = [
        (Path(frame.filename).name, frame.name)
        for frame in traceback.extract_tb(raised.__traceback__)
    ]
    assert (
        "test_search_parity_matrix.py",
        "test_no_target_call_is_unchanged_on_every_cell",
    ) in frames, frames
