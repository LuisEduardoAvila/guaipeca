"""Mixed-grain aggregation refusal (#275, AC9).

The refusal lives at two boundaries: at the end of ``load_golden_set`` (so
``main`` reaches it before any index work) and at the top of ``evaluate_mode``
(so a direct caller that combines two already-loaded lists reaches it too).
A single query file cannot mix grains, so only the ``evaluate_mode``
re-assertion is reachable from the outside -- this test drives it as a direct
caller, never through the CLI, because ``--queries`` takes one path and
``main`` loads it once.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import eval_retrieval as er

GOLDEN = ROOT / "benchmarks" / "fixture" / "golden.yaml"
DATA_DIR = Path(os.path.expanduser("~/.guaipeca/benchmark-data"))


class _ExplodingSearcher:
    """Any search attempt fails the test: the refusal must fire before it."""

    class config:
        class search:
            toc_rerank = False

    def search(self, *a, **k):
        raise AssertionError("search reached: the refusal did not fire first")

    def search_bm25(self, *a, **k):
        raise AssertionError("search_bm25 reached: the refusal did not fire first")


def _listing() -> list[str]:
    """Recursive names-only listing of the index data directory.

    ``gen-*`` lives at ``corpora/<corpus>/gen-*``, so a top-level listing would
    pass vacuously after a build.
    """
    return sorted(str(p) for p in DATA_DIR.rglob("*"))


def _grained(tmp_path, grain: str) -> Path:
    """golden.yaml with one top-level grain header; no query row touched."""
    out = tmp_path / f"golden-{grain}.yaml"
    out.write_text(
        f"evidence_grain: {grain}\n" + GOLDEN.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    return out


def test_mixed_grain_aggregation_is_refused_before_any_index_work(tmp_path):
    """Two loaded lists of different grains cannot be aggregated (AC9).

    Break caught: deleting the ``_require_single_grain(queries)`` call in
    ``evaluate_mode`` makes this raise AssertionError from ``search`` instead
    of SystemExit.
    """
    q_chunk = er.load_golden_set(str(GOLDEN))
    q_section = er.load_golden_set(str(_grained(tmp_path, "section")))
    assert q_chunk[0]["evidence_grain"] == "chunk"
    assert q_section[0]["evidence_grain"] == "section"

    before = _listing()
    with pytest.raises(SystemExit) as excinfo:
        er.evaluate_mode(
            _ExplodingSearcher(),
            q_chunk + q_section,
            mode="dense",
            cutoffs=(5, 10),
            budget=8000,
        )
    after = _listing()

    exc = excinfo.value
    # Assert the type and a truthy non-zero code, not a hard-coded 1: the
    # idiom is a bare SystemExit(message), but it may carry a code one day.
    assert exc.code
    message = str(exc)
    assert message.startswith("error:")
    assert "'chunk'" in message, message
    assert "'section'" in message, message
    assert "refusing to aggregate across grains" in message
    # The first query of each grain in list order, as query text.
    assert q_chunk[0]["query"] in message
    assert q_section[0]["query"] in message
    assert before == after, "the refusal built or touched the index"


@pytest.mark.parametrize("grain", ["chunk", "section", "file"])
def test_single_grain_list_is_accepted_at_both_boundaries(tmp_path, grain):
    """One grain, however spelled, passes the loader and evaluate_mode (AC9).

    Break caught: an equality check against a fixed grain instead of against
    the first query's grain reddens two of the three arms.
    """
    path = GOLDEN if grain == "chunk" else _grained(tmp_path, grain)
    queries = er.load_golden_set(str(path))
    assert {q["evidence_grain"] for q in queries} == {grain}

    # No exception: the check returns silently.
    er._require_single_grain(queries)
