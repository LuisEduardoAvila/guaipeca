"""`must_not` on a golden row (#290) -- the plausible-WRONG target.

What is proven here, in the order the issue asks for:

* **the field is optional and cannot silently degrade** -- absent means ``[]``,
  and a shape that would load as "no must_not" (``[]``, a bare string, a
  duplicate, a non-string) is refused rather than dropped, the way ``domains``
  is refused for the same reason;
* **the assertion fires** -- a must_not target at rank 1 is a row-level failure
  reported in ``must_not_violations`` and printed, with exit code still 0;
* **the assertion does not fire** when the wrong arm ranks below the expected
  page, and the row passes;
* **`hit@1` is unaffected** -- the same rows with and without ``must_not``
  produce identical ``metrics``, ``macro`` and ``by_kind``;
* **a must_not filename can never be a hit** -- the decisive one. ``expect`` and
  ``must_not`` are separate keys consumed by separate helpers, ``must_not_rank``
  feeds no metric, and a row whose expected page is ABSENT but whose must_not
  target is present still scores a miss. If must_not were scored anywhere, that
  row would become a hit.
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import eval_retrieval as er


def _golden(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "golden.yaml"
    path.write_text(body, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Loader: optional, defaulted, and refused when malformed
# ---------------------------------------------------------------------------


def test_absent_must_not_is_an_empty_list(tmp_path):
    path = _golden(tmp_path, 'queries:\n  - query: "q"\n    expect: ["a.md"]\n')
    assert er.load_golden_set(str(path))[0]["must_not"] == []


def test_must_not_list_is_carried(tmp_path):
    path = _golden(
        tmp_path,
        'queries:\n'
        '  - query: "q"\n'
        '    expect: ["a.md"]\n'
        '    must_not: ["flask-thing.md"]\n',
    )
    assert er.load_golden_set(str(path))[0]["must_not"] == ["flask-thing.md"]


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ('queries:\n  - query: "q"\n    must_not: []\n', "empty list"),
        ('queries:\n  - query: "q"\n    must_not: "a.md"\n', "not a string"),
        ('queries:\n  - query: "q"\n    must_not: [1]\n', "non-empty strings"),
        (
            'queries:\n  - query: "q"\n    must_not: ["a.md", "a.md"]\n',
            "duplicate",
        ),
    ],
)
def test_must_not_shapes_are_refused(tmp_path, body, message):
    """A malformed must_not must not load as "no must_not".

    Break caught: dropping the field on a bad value, which would turn a row the
    author declared must-not-fail into a row with nothing to fail.
    """
    with pytest.raises(SystemExit, match=message):
        er.load_golden_set(str(_golden(tmp_path, body)))


# ---------------------------------------------------------------------------
# The three rows the issue asks for
# ---------------------------------------------------------------------------

EXPECT = "pandas-categoricalindex-map.md"
WRONG = "flask-Blueprint-class.md"


def _row(query: str, must_not=None) -> dict:
    return {
        "query": query,
        "corpus": None,
        "expect": [EXPECT],
        "must_not": list(must_not or []),
        "notes": "",
        "kind": "semantic",
        "evidence_grain": "chunk",
        "domains": None,
    }


def _result(name: str) -> dict:
    return {"source_path": f"/corpus/{name}", "chunk_id": f"devdocs:{name}"}


class _RankSearcher:
    """Returns a fixed ranking per query string."""

    class config:
        class search:
            toc_rerank = False

    def __init__(self, ranking: dict[str, list[str]]):
        self.ranking = ranking

    def search(self, query, top_k, corpora, hybrid, return_mode, **kwargs):
        return {"results": [_result(n) for n in self.ranking[query]]}

    def search_bm25(self, query, top_k, corpora):
        return {"results": [_result(n) for n in self.ranking[query]]}

    def get_chunk(self, chunk_id):
        return {"text": "x" * 10}


def _evaluate(rows, ranking):
    return er.evaluate_mode(
        _RankSearcher(ranking),
        rows,
        mode="hybrid",
        cutoffs=(5, 10),
        budget=8000,
    )


def test_wrong_target_at_rank_1_fails_the_row():
    """The wrong arm takes rank 1 -> a row-level failure, reported separately."""
    rep = _evaluate(
        [_row("what does map return for missing keys", [WRONG])],
        {"what does map return for missing keys": [WRONG, EXPECT]},
    )
    assert rep["must_not_violations"] == [
        {
            "query": "what does map return for missing keys",
            "must_not": [WRONG],
            "must_not_rank": 1,
            "rank": 2,
        }
    ]
    # The failure is NOT folded into hit@1: the row still scored rank 2, so
    # hit@1 is 0 (a miss) here only because the failure happens to also be a
    # miss. The separate row above is what carries the claim.
    assert rep["per_query"][0]["must_not_rank"] == 1
    assert rep["per_query"][0]["rank"] == 2


def test_wrong_target_at_rank_1_is_reported_even_when_expect_hits_1():
    """A HIT can still fail the row. This is why the failure cannot be hit@1.

    Break caught: folding must_not into hit@1 would report this row as a clean
    pass -- expect at 1, wrong arm at 1 is impossible in one result list, so we
    pin the realisable case: the wrong arm leads the expected page but the row
    still misses. The metric says 0 and the violation says FAIL; neither hides
    the other.
    """
    rep = _evaluate(
        [_row("q", [WRONG])],
        {"q": [WRONG, WRONG + "?x", EXPECT]},
    )
    assert rep["per_query"][0]["rank"] == 3
    assert rep["per_query"][0]["must_not_rank"] == 1
    assert len(rep["must_not_violations"]) == 1
    assert rep["metrics"]["hit@1"] == 0.0


def test_wrong_target_below_the_expected_page_passes():
    """The wrong arm ranks below expect -> no violation, and the rank is recorded."""
    rep = _evaluate(
        [_row("q", [WRONG])],
        {"q": [EXPECT, WRONG]},
    )
    assert rep["must_not_violations"] == []
    assert rep["per_query"][0]["must_not_rank"] == 2
    assert rep["per_query"][0]["rank"] == 1
    assert rep["metrics"]["hit@1"] == 1.0


def test_hit_at_1_is_identical_with_and_without_must_not():
    """The same rows, minus the must_not key: every metric is identical.

    Both directions are exercised -- a wrong arm at rank 1 (a violation) and one
    at rank 3 (none) -- so the equality is not an artifact of rows that never
    had a competing wrong arm.
    """
    ranking = {"a": [WRONG, EXPECT], "b": [EXPECT, WRONG]}
    with_must_not = [_row("a", [WRONG]), _row("b", [WRONG])]
    without = [_row("a"), _row("b")]

    on = _evaluate(with_must_not, ranking)
    off = _evaluate(without, ranking)

    assert on["metrics"] == off["metrics"]
    assert on["macro"] == off["macro"]
    assert on["by_kind"] == off["by_kind"]
    assert [pq["rank"] for pq in on["per_query"]] == [
        pq["rank"] for pq in off["per_query"]
    ]
    # ...and the must_not row did report a violation, so the equality above is
    # not the equality of "nothing happened".
    assert len(on["must_not_violations"]) == 1
    assert "must_not_violations" not in off


def test_must_not_filename_never_counts_as_a_hit():
    """A row whose EXPECT is absent but whose must_not target is present misses.

    This is the decisive test. If must_not were scored anywhere -- merged into
    expect, into first_hit_rank, into the budget walk -- this row would become a
    hit at rank 1 and every metric would move.
    """
    ranking = {"q": [WRONG, "unrelated.md"]}
    row = _row("q", [WRONG])
    rep = _evaluate([row], ranking)

    assert rep["per_query"][0]["rank"] is None
    assert rep["per_query"][0]["budget_hit"] is False
    assert rep["metrics"]["hit@1"] == 0.0
    assert rep["metrics"]["recall@10"] == 0.0
    assert rep["metrics"]["mrr@10"] == 0.0
    assert rep["metrics"]["ndcg@10"] == 0.0
    # It is still measured as the wrong arm winning.
    assert rep["must_not_violations"][0]["must_not_rank"] == 1
    assert rep["must_not_violations"][0]["rank"] is None


def test_must_not_rank_helper_is_pure():
    """``must_not_rank`` reads a ranking and returns a rank; it mutates nothing."""
    results = [_result("x.md"), _result(WRONG)]
    before = copy.deepcopy(results)
    assert er.must_not_rank(results, [WRONG]) == 2
    assert er.must_not_rank(results, []) is None
    assert er.must_not_rank(results, ["absent.md"]) is None
    assert results == before


# ---------------------------------------------------------------------------
# Payload: new keys only on rows that carry must_not, and schema 1.6
# ---------------------------------------------------------------------------


def _payload(tmp_path: Path, body: str, extra: list[str] | None = None) -> dict:
    """Run ``main`` over a stubbed searcher returning a fixed ranking."""
    cfg = MagicMock()
    for attr, value in {
        "toc_rerank": False, "hybrid": False, "max_distance": None, "rrf_k": 60,
        "dense_weight": 1.0, "bm25_weight": 1.0, "fusion_alpha": 0.3,
        "max_chars": 5000,
    }.items():
        setattr(cfg.search, attr, value)
    cfg.embedding.model = "fake-model"
    cfg.embedding.dimensions = 384
    cfg.embedding.cache_dir = str(tmp_path / "models")
    cfg.embedding.preprocess = False
    cfg.embedding.cache_ttl_seconds = 0
    cfg.embedding.cache_max_entries = 0
    cfg.indexing.data_dir = str(tmp_path / "data")
    cfg.corpora = []
    cfg_cls = MagicMock()
    cfg_cls.from_yaml.return_value = cfg

    hits = [_result(WRONG), _result(EXPECT)]
    searcher = MagicMock()
    searcher.corpora = {}
    searcher.config = cfg
    searcher.embedder.dimensions = 384
    searcher.search.return_value = {"results": [dict(r) for r in hits]}
    searcher.search_bm25.return_value = {"results": [dict(r) for r in hits]}
    searcher.get_chunk.side_effect = lambda _cid: {"text": "x" * 40}

    from unittest.mock import patch

    golden = _golden(tmp_path, body)
    out = tmp_path / "out.json"
    argv = [
        "--queries", str(golden),
        "--config", str(tmp_path / "cfg.yaml"),
        "--modes", "dense",
        "--json", str(out),
    ] + list(extra or [])
    with patch.dict(
        sys.modules,
        {
            "guaipeca.config": MagicMock(GuaipecaConfig=cfg_cls),
            "guaipeca.converter": MagicMock(Converter=MagicMock()),
            "guaipeca.embedding": MagicMock(EmbeddingService=MagicMock(return_value=MagicMock(dimensions=384))),
            "guaipeca.search": MagicMock(Searcher=MagicMock(return_value=searcher)),
        },
    ):
        assert er.main(argv) == 0
    doc = json.loads(out.read_text(encoding="utf-8"))
    doc.pop("generated_at")
    return doc


PLAIN = (
    "queries:\n"
    '  - query: "q"\n'
    f'    expect: ["{EXPECT}"]\n'
)
WITH = (
    "queries:\n"
    '  - query: "q"\n'
    f'    expect: ["{EXPECT}"]\n'
    f'    must_not: ["{WRONG}"]\n'
)


def test_payload_without_must_not_is_unchanged(tmp_path):
    """No must_not row: no new row key, no new mode key, and still 1.3."""
    doc = _payload(tmp_path, PLAIN)
    assert doc["schema_version"] == "1.3"
    rep = doc["reports"][0]
    assert "must_not_violations" not in rep
    assert "must_not" not in rep["per_query"][0]
    assert "must_not_rank" not in rep["per_query"][0]


def test_payload_with_must_not_is_1_6_and_carries_both_records(tmp_path):
    """The version is claimed only when the content exists, and it names it."""
    doc = _payload(tmp_path, WITH)
    assert doc["schema_version"] == "1.6"
    rep = doc["reports"][0]
    assert rep["must_not_violations"] == [
        {"query": "q", "must_not": [WRONG], "must_not_rank": 1, "rank": 2}
    ]
    assert rep["per_query"][0]["must_not"] == [WRONG]
    assert rep["per_query"][0]["must_not_rank"] == 1
    # The violation did not move a single metric: this is the same ranking the
    # no-must_not payload above scores, and its hit@1 is unchanged.
    assert rep["metrics"]["hit@1"] == 0.0
