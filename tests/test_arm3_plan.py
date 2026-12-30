"""The harness's ``--scope-plan`` reader (#287 T3).

Arm 3's selector writes a plan; the harness consumes it. What is proven here:

* a plan row's ``chosen_member`` becomes the row's scope, ``scope.source`` is
  ``"plan"``, and an abstaining row runs **unscoped** and says so;
* a plan is refused (``SystemExit``, no JSON) when it carries ``expect``, when
  its rows differ in length or order from the golden set, when a row's query
  digest disagrees, when its rationale/taxonomy digest disagrees, and with
  bm25 — the same refusal ``--domains`` gets;
* the payload's provenance records the plan's path, digest and weighting;
* a run **without** ``--scope-plan`` is unchanged (the existing 1.3/1.5 pins in
  ``test_eval_scope.py`` are the other half of that proof).
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

import eval_retrieval as er

FIXTURE = ROOT / "benchmarks" / "fixture"


pytest_plugins = ["tests.test_eval_scope"]


def _plan(tmp_path: Path, rows: list[dict], **header) -> Path:
    payload = {
        "selector": "tools/select_scope.py",
        "weighting": "A",
        "cue_weight": 3,
        "reason_weight": 1,
        **header,
        "selections": rows,
    }
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _queries(*specs) -> list[dict]:
    """``specs`` is (query, member-or-None) per row, in order."""
    return er.load_golden_set(str(_write_golden(_tmp_for(specs), specs)))


def _tmp_for(specs):
    import tempfile

    return Path(tempfile.mkdtemp())


def _write_golden(tmp_path: Path, specs) -> Path:
    body = "queries:\n"
    for query, member in specs:
        body += f'  - query: "{query}"\n    expect: ["a.md"]\n'
        if member is not None:
            body += f"    domains: [{member}]\n"
    path = tmp_path / "golden.yaml"
    path.write_text(body, encoding="utf-8")
    return path


def _plan_rows(specs) -> list[dict]:
    rows = []
    for index, (query, member) in enumerate(specs, start=1):
        rows.append(
            {
                "query": query,
                "query_idx": index,
                "query_sha256": hashlib.sha256(query.encode()).hexdigest(),
                "chosen_member": member,
                "chosen_document": "a.md" if member else None,
                "score": 3 if member else 0,
                "margin": 3 if member else 0,
                "abstain": member is None,
                "abstain_reason": None if member else "no_tokens_matched",
                "weighting": "A",
                "rationale_sha256": None,
                "taxonomy_sha256": None,
                "candidates": [],
            }
        )
    return rows


# ---- the reader ----------------------------------------------------------


def test_plan_member_becomes_the_row_scope(tmp_path):
    golden = _write_golden(
        tmp_path, [("q one", "dom:ops@1"), ("q two", "dom:reference@1")]
    )
    queries = er.load_golden_set(str(golden))
    plan = er.load_scope_plan(
        str(_plan(tmp_path, _plan_rows([("q one", "dom:ops@1"),
                                       ("q two", "dom:reference@1")]))),
        queries,
    )

    assert plan["members"] == {1: "dom:ops@1", 2: "dom:reference@1"}
    assert plan["weighting"] == "A"
    assert plan["abstentions"] == 0
    assert len(plan["sha256"]) == 64


def test_plan_abstention_is_unscoped_and_recorded(tmp_path):
    specs = [("q one", "dom:ops@1"), ("q two", None)]
    golden = _write_golden(tmp_path, specs)
    queries = er.load_golden_set(str(golden))
    plan = er.load_scope_plan(str(_plan(tmp_path, _plan_rows(specs))), queries)

    assert plan["members"] == {1: "dom:ops@1", 2: None}
    assert plan["abstentions"] == 1


def test_plan_is_refused_when_it_carries_expect(tmp_path):
    golden = _write_golden(tmp_path, [("q one", "dom:ops@1")])
    queries = er.load_golden_set(str(golden))
    rows = _plan_rows([("q one", "dom:ops@1")])
    rows[0]["expect"] = ["a.md"]
    path = _plan(tmp_path, rows)

    with pytest.raises(SystemExit, match="unknown key|expect"):
        er.load_scope_plan(str(path), queries)


def test_plan_is_refused_when_a_row_count_differs(tmp_path):
    golden = _write_golden(tmp_path, [("q one", "dom:ops@1"),
                                      ("q two", "dom:ops@1")])
    queries = er.load_golden_set(str(golden))
    path = _plan(tmp_path, _plan_rows([("q one", "dom:ops@1")]))

    with pytest.raises(SystemExit, match="rows, the golden set"):
        er.load_scope_plan(str(path), queries)


def test_plan_is_refused_when_the_row_order_differs(tmp_path):
    specs = [("q one", "dom:ops@1"), ("q two", "dom:reference@1")]
    golden = _write_golden(tmp_path, specs)
    queries = er.load_golden_set(str(golden))
    rows = _plan_rows(specs)
    rows[0], rows[1] = rows[1], rows[0]
    path = _plan(tmp_path, rows)

    with pytest.raises(SystemExit, match="does not match the golden"):
        er.load_scope_plan(str(path), queries)


def test_plan_is_refused_when_a_rationale_digest_differs(tmp_path):
    golden = _write_golden(tmp_path, [("q one", "dom:ops@1")])
    queries = er.load_golden_set(str(golden))
    path = _plan(
        tmp_path,
        _plan_rows([("q one", "dom:ops@1")]),
        rationale_sha256="0" * 64,
    )

    with pytest.raises(SystemExit, match="made against another taxonomy"):
        er.load_scope_plan(str(path), queries)


def test_plan_is_refused_when_a_row_neither_abstains_nor_names_a_member(tmp_path):
    golden = _write_golden(tmp_path, [("q one", "dom:ops@1")])
    queries = er.load_golden_set(str(golden))
    rows = _plan_rows([("q one", "dom:ops@1")])
    rows[0]["chosen_member"] = None
    path = _plan(tmp_path, rows)

    with pytest.raises(SystemExit, match="neither abstaining"):
        er.load_scope_plan(str(path), queries)


# ---- main: precedence and refusal before index work ---------------------


def test_main_plan_scopes_the_row_and_writes_1_5(tmp_path, _stub_deps):
    golden = _write_golden(tmp_path, [("q one", None)])
    _stub_deps.search.return_value = {
        "results": [{"source_path": "/docs/a.md", "chunk_id": "c"}],
        "total": 1,
    }
    plan = _plan(tmp_path, _plan_rows([("q one", "dom:ops@1")]))
    out = tmp_path / "out.json"

    assert er.main([
        "--queries", str(golden),
        "--config", str(tmp_path / "cfg.yaml"),
        "--modes", "hybrid",
        "--scope-plan", str(plan),
        "--json", str(out),
    ]) == 0

    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["schema_version"] == "1.5"
    scope = payload["reports"][0]["per_query"][0]["scope"]
    assert scope["source"] == "plan"
    assert scope["domains"] == ["dom:ops@1"]
    assert scope["plan"]["weighting"] == "A"
    assert scope["plan"]["abstain"] is False
    assert payload["provenance"]["scope"]["plan"]["sha256"] == scope["plan"]["plan_sha256"]
    assert _stub_deps.search.call_args.kwargs["domains"] == ["dom:ops@1"]


def test_main_abstaining_plan_row_runs_unscoped(tmp_path, _stub_deps):
    golden = _write_golden(tmp_path, [("q one", None)])
    _stub_deps.search.return_value = {
        "results": [{"source_path": "/docs/a.md", "chunk_id": "c"}],
        "total": 1,
    }
    plan = _plan(tmp_path, _plan_rows([("q one", None)]))
    out = tmp_path / "out.json"

    assert er.main([
        "--queries", str(golden),
        "--config", str(tmp_path / "cfg.yaml"),
        "--modes", "hybrid",
        "--scope-plan", str(plan),
        "--json", str(out),
    ]) == 0

    payload = json.loads(out.read_text(encoding="utf-8"))
    scope = payload["reports"][0]["per_query"][0]["scope"]
    assert scope["source"] == "plan"
    assert scope["domains"] == []
    assert scope["plan"]["abstain"] is True
    # The abstention is recorded, and the search call carried no scope.
    assert "domains" not in _stub_deps.search.call_args.kwargs


def test_main_refuses_plan_with_bm25_before_index_work(
    tmp_path, _stub_deps
):
    golden = _write_golden(tmp_path, [("q one", None)])
    plan = _plan(tmp_path, _plan_rows([("q one", "dom:ops@1")]))
    out = tmp_path / "out.json"

    with pytest.raises(SystemExit, match="cannot scope the bm25"):
        er.main([
            "--queries", str(golden),
            "--config", str(tmp_path / "cfg.yaml"),
            "--modes", "bm25",
            "--scope-plan", str(plan),
            "--json", str(out),
        ])
    assert not out.exists()
    assert not _stub_deps.index_corpus.called


def test_main_refuses_plan_together_with_domains(tmp_path, _stub_deps):
    golden = _write_golden(tmp_path, [("q one", None)])
    plan = _plan(tmp_path, _plan_rows([("q one", "dom:ops@1")]))

    with pytest.raises(SystemExit, match="two different scopes"):
        er.main([
            "--queries", str(golden),
            "--config", str(tmp_path / "cfg.yaml"),
            "--modes", "hybrid",
            "--scope-plan", str(plan),
            "--domains", "dom:ops@1",
        ])
    assert not _stub_deps.search.called


def test_main_refuses_plan_when_the_fixture_carries_domains(
    tmp_path, _stub_deps
):
    golden = _write_golden(tmp_path, [("q one", "dom:ops@1")])
    plan = _plan(tmp_path, _plan_rows([("q one", "dom:ops@1")]))

    with pytest.raises(SystemExit, match="golden row's own 'domains:'"):
        er.main([
            "--queries", str(golden),
            "--config", str(tmp_path / "cfg.yaml"),
            "--modes", "hybrid",
            "--scope-plan", str(plan),
        ])


# ---- the shipped plan file, over the shipped questions -------------------


def test_the_real_selector_plan_over_the_real_golden_set(tmp_path):
    """End to end: the selector's output loaded against ``golden.yaml``.

    ``golden.yaml`` carries ``expect:``, so the *selector* must be handed a
    query-only copy; the harness then receives the plan and the full golden
    set. That split is the arm.
    """
    import select_scope

    golden_rows = er.load_golden_set(str(FIXTURE / "golden.yaml"))
    query_only = [{"query": row["query"]} for row in golden_rows]
    selector_input = tmp_path / "queries.yaml"
    selector_input.write_text(
        json.dumps({"queries": query_only}), encoding="utf-8"
    )
    plan_path = tmp_path / "plan.json"
    assert select_scope.main([
        "--queries", str(selector_input),
        "--json", str(plan_path),
    ]) == 0

    plan = er.load_scope_plan(str(plan_path), golden_rows)

    assert plan["rows"] == 25
    assert plan["abstentions"] == 6
    assert plan["members"][1] == "dom:reference@1"
    assert plan["members"][5] == "dom:reference@1"  # the measured wrong pick
    for index in (3, 12, 15, 16, 22, 24):
        assert plan["members"][index] is None
