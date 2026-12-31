"""The harness's ``--scope-plan`` reader (#287 T3, review F4).

Arm 3's selector writes a plan; the harness consumes it. What is proven here:

* a plan row's ``chosen_member`` becomes the row's scope, ``scope.source`` is
  ``"plan"``, and an abstaining row runs **unscoped** and says so;
* a plan is refused (``SystemExit``, no JSON) when it carries ``expect``, when
  its rows differ in length or order from the golden set, when a row's query
  digest disagrees, when its rationale/taxonomy digest is absent or disagrees,
  and with bm25 — the same refusal ``--domains`` gets;
* a plan is refused when it is **not the selector's output**: every decision is
  recomputed from the query text and the rationale, so a hand-written
  all-oracle table cannot be substituted (review F4);
* the payload's provenance records the plan's path, digest and weighting;
* ``golden-arm3.yaml`` is the committed per-row scope, its questions equal
  ``golden.yaml``'s, and its rows digest equals every other arm's (T8);
* a run **without** ``--scope-plan`` is unchanged (the existing 1.3/1.5 pins in
  ``test_eval_scope.py`` are the other half of that proof).
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

import eval_retrieval as er
import select_scope

FIXTURE = ROOT / "benchmarks" / "fixture"
SCOPE_RUNS = ROOT / "benchmarks" / "scope-runs"

ROWS_SHA256 = "17da8c337e775831c561e932f37092fbdda8fad891b6857b58e79086f567f89d"

pytest_plugins = ["tests.test_eval_scope"]

RATIONALE = select_scope.load_rationale(FIXTURE / "domains.rationale.yaml")
GOLDEN = er.load_golden_set(str(FIXTURE / "golden.yaml"))


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _rows_digest(queries: list[dict]) -> str:
    """The harness's question digest: the rows without their scopes."""
    canonical = [
        {
            key: query[key]
            for key in ("query", "corpus", "expect", "notes", "kind",
                        "evidence_grain")
        }
        for query in queries
    ]
    return hashlib.sha256(
        json.dumps(
            canonical, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()


def _golden(tmp_path: Path, indices: list[int], domains: dict | None = None) -> Path:
    """A real golden set with only ``indices`` (1-based) from ``golden.yaml``."""
    rows = []
    for index in indices:
        source = GOLDEN[index - 1]
        row = {
            "query": source["query"],
            "corpus": source["corpus"],
            "expect": source["expect"],
            "kind": source["kind"],
        }
        if source["notes"]:
            row["notes"] = source["notes"]
        if domains and index in domains:
            row["domains"] = domains[index]
        rows.append(row)
    path = tmp_path / "golden.yaml"
    path.write_text(
        yaml.safe_dump({"queries": rows}, width=1000, sort_keys=False),
        encoding="utf-8",
    )
    return path


def _selection_rows(queries: list[dict], weighting: str = "A") -> list[dict]:
    """The selector's real output for ``queries``, in the plan's row shape."""
    return [
        {
            "query": query["query"],
            "query_idx": index,
            **select_scope.select(query["query"], RATIONALE, weighting),
        }
        for index, query in enumerate(queries, start=1)
    ]


def _plan(tmp_path: Path, rows: list[dict], **header) -> Path:
    payload = {
        "selector": "tools/select_scope.py",
        "weighting": "A",
        "cue_weight": 3,
        "reason_weight": 1,
        "rationale_sha256": _digest(FIXTURE / "domains.rationale.yaml"),
        "taxonomy_sha256": _digest(FIXTURE / "domains.yaml"),
        **header,
        "selections": rows,
    }
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


# ---- the reader ----------------------------------------------------------


def test_plan_member_becomes_the_row_scope(tmp_path):
    golden = _golden(tmp_path, [1, 2])
    queries = er.load_golden_set(str(golden))
    plan = er.load_scope_plan(
        str(_plan(tmp_path, _selection_rows(queries))), queries
    )

    assert plan["members"] == {1: "dom:reference@1", 2: "dom:reference@1"}
    assert plan["weighting"] == "A"
    assert plan["abstentions"] == 0
    assert len(plan["sha256"]) == 64


def test_plan_abstention_is_unscoped_and_recorded(tmp_path):
    golden = _golden(tmp_path, [3])
    queries = er.load_golden_set(str(golden))
    plan = er.load_scope_plan(
        str(_plan(tmp_path, _selection_rows(queries))), queries
    )

    assert plan["members"] == {1: None}
    assert plan["abstentions"] == 1


def test_plan_is_refused_when_it_carries_expect(tmp_path):
    golden = _golden(tmp_path, [1])
    queries = er.load_golden_set(str(golden))
    rows = _selection_rows(queries)
    rows[0]["expect"] = ["api_reference.md"]
    path = _plan(tmp_path, rows)

    with pytest.raises(SystemExit, match="unknown key|expect"):
        er.load_scope_plan(str(path), queries)


def test_plan_is_refused_when_a_row_count_differs(tmp_path):
    golden = _golden(tmp_path, [1, 2])
    queries = er.load_golden_set(str(golden))
    path = _plan(tmp_path, _selection_rows(queries)[:1])

    with pytest.raises(SystemExit, match="rows, the golden set"):
        er.load_scope_plan(str(path), queries)


def test_plan_is_refused_when_the_row_order_differs(tmp_path):
    golden = _golden(tmp_path, [1, 2])
    queries = er.load_golden_set(str(golden))
    rows = _selection_rows(queries)
    rows[0], rows[1] = rows[1], rows[0]
    path = _plan(tmp_path, rows)

    with pytest.raises(SystemExit, match="does not match the golden"):
        er.load_scope_plan(str(path), queries)


def test_plan_is_refused_when_a_rationale_digest_differs(tmp_path):
    golden = _golden(tmp_path, [1])
    queries = er.load_golden_set(str(golden))
    path = _plan(
        tmp_path,
        _selection_rows(queries),
        rationale_sha256="0" * 64,
    )

    with pytest.raises(SystemExit, match="made against another taxonomy"):
        er.load_scope_plan(str(path), queries)


def test_plan_is_refused_without_a_digest_binding(tmp_path):
    golden = _golden(tmp_path, [1])
    queries = er.load_golden_set(str(golden))
    path = _plan(tmp_path, _selection_rows(queries), rationale_sha256=None)

    with pytest.raises(SystemExit, match="has no rationale_sha256"):
        er.load_scope_plan(str(path), queries)


def test_plan_is_refused_when_a_row_neither_abstains_nor_names_a_member(tmp_path):
    golden = _golden(tmp_path, [1])
    queries = er.load_golden_set(str(golden))
    rows = _selection_rows(queries)
    rows[0]["chosen_member"] = None
    path = _plan(tmp_path, rows)

    with pytest.raises(SystemExit, match="neither abstaining"):
        er.load_scope_plan(str(path), queries)


# ---- the binding (review F4) --------------------------------------------


def test_a_hand_written_all_oracle_plan_is_refused(tmp_path):
    """The reviewer's reproduction: correct digests, every member the oracle's.

    The plan below is the committed selection record with each
    ``chosen_member`` replaced by the member that holds the expected file and
    every abstention forced to a pick. It carries the right query and
    rationale digests and claims to be the selector's output; the reader must
    still refuse it.
    """
    queries = er.load_golden_set(str(FIXTURE / "golden.yaml"))
    hand = json.loads(
        (SCOPE_RUNS / "arm3-selection-A.json").read_text(encoding="utf-8")
    )
    for record, query in zip(hand["selections"], queries):
        record["chosen_member"] = (
            RATIONALE["documents"][query["expect"][0]]["domains"][0]
        )
        record["chosen_document"] = query["expect"][0]
        record["abstain"] = False
        record["abstain_reason"] = None
    path = tmp_path / "hand-written-plan.json"
    path.write_text(json.dumps(hand), encoding="utf-8")

    with pytest.raises(SystemExit, match="not the selector's decision"):
        er.load_scope_plan(str(path), queries)


def test_a_plan_naming_a_member_outside_the_taxonomy_is_refused(tmp_path):
    golden = _golden(tmp_path, [1])
    queries = er.load_golden_set(str(golden))
    rows = _selection_rows(queries)
    rows[0]["chosen_member"] = "dom:nope@9"
    path = _plan(tmp_path, rows)

    with pytest.raises(SystemExit, match="not a non-reserved member"):
        er.load_scope_plan(str(path), queries)


# ---- main: precedence and refusal before index work ---------------------


from tests.test_eval_scope import _stub_corpus


def test_main_plan_scopes_the_row_and_writes_1_7(tmp_path, _stub_deps):
    golden = _golden(tmp_path, [1])
    queries = er.load_golden_set(str(golden))
    # #297: a scoped run must evidence the assignment it applied; give the
    # searcher a coherent generation whose records keep two documents in the
    # plan's scope (so G3 does not fire).
    _stub_deps.corpora = _stub_corpus(
        tmp_path,
        {"a.md": ["dom:reference@1"], "b.md": ["dom:reference@1"]},
    )
    _stub_deps.search.return_value = {
        "results": [{"source_path": "/docs/a.md", "chunk_id": "c"}],
        "total": 1,
    }
    plan = _plan(tmp_path, _selection_rows(queries))
    out = tmp_path / "out.json"

    assert er.main([
        "--queries", str(golden),
        "--config", str(tmp_path / "cfg.yaml"),
        "--modes", "hybrid",
        "--scope-plan", str(plan),
        "--json", str(out),
    ]) == 0

    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["schema_version"] == "1.7"
    membership = payload["provenance"]["corpora"]["benchmark-docs"][
        "override"
    ]["membership"]
    assert membership["applied_sha256"] == membership["on_disk_sha256"]
    assert membership["documents"] == 2
    scope = payload["reports"][0]["per_query"][0]["scope"]
    assert scope["source"] == "plan"
    assert scope["domains"] == ["dom:reference@1"]
    assert scope["plan"]["weighting"] == "A"
    assert scope["plan"]["abstain"] is False
    assert payload["provenance"]["scope"]["plan"]["sha256"] == scope["plan"]["plan_sha256"]
    assert _stub_deps.search.call_args.kwargs["domains"] == ["dom:reference@1"]


def test_main_abstaining_plan_row_runs_unscoped(tmp_path, _stub_deps):
    """The empty-inventory state: an abstaining plan row still runs unscoped.

    This is a valid test of a generation that holds no records at all
    (``_stub_deps.corpora = {}``): ``partition_gate`` returns ``None`` before
    any row is built, so it never reaches the dead-row guard or the ``mean 0``
    branch. It is **not** proof of T5 criterion 3 — that case is only reachable
    on a populated generation, and
    ``test_main_abstaining_plan_publishes_on_a_populated_generation`` is the
    test that pins it (#297 F3).
    """
    golden = _golden(tmp_path, [3])
    queries = er.load_golden_set(str(golden))
    _stub_deps.search.return_value = {
        "results": [{"source_path": "/docs/a.md", "chunk_id": "c"}],
        "total": 1,
    }
    plan = _plan(tmp_path, _selection_rows(queries))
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


def test_main_abstaining_plan_publishes_on_a_populated_generation(
    tmp_path, _stub_deps, capsys
):
    """T5 criterion 3 on a real generation (#297 F3).

    An all-abstaining ``--scope-plan`` applies no scope, so G3 has no scope
    claim to falsify: it must publish, record the abstention, and neither
    refuse on ``mean 0`` nor print the floor warning. Before F3 this run
    refused with ``the scope keeps 0 documents in all 0 scoped row(s)``; the
    old test could not see it because it ran with an empty inventory, where
    ``documents: None`` cannot exist.
    """
    golden = _golden(tmp_path, [3])
    queries = er.load_golden_set(str(golden))
    _stub_deps.corpora = _stub_corpus(
        tmp_path, {"a.md": ["dom:reference@1"], "b.md": ["dom:reference@1"]}
    )
    _stub_deps.search.return_value = {
        "results": [{"source_path": "/docs/a.md", "chunk_id": "c"}],
        "total": 1,
    }
    plan = _plan(tmp_path, _selection_rows(queries))
    out = tmp_path / "out.json"

    assert er.main([
        "--queries", str(golden),
        "--config", str(tmp_path / "cfg.yaml"),
        "--modes", "hybrid",
        "--scope-plan", str(plan),
        "--json", str(out),
    ]) == 0

    captured = capsys.readouterr()
    assert "G3 refuses this run" not in captured.err
    assert "below" not in captured.err
    payload = json.loads(out.read_text(encoding="utf-8"))
    scope = payload["reports"][0]["per_query"][0]["scope"]
    assert scope["source"] == "plan"
    assert scope["domains"] == []
    assert scope["plan"]["abstain"] is True
    assert "domains" not in _stub_deps.search.call_args.kwargs


def test_main_refuses_plan_with_bm25_before_index_work(
    tmp_path, _stub_deps
):
    golden = _golden(tmp_path, [1])
    queries = er.load_golden_set(str(golden))
    plan = _plan(tmp_path, _selection_rows(queries))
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
    golden = _golden(tmp_path, [1])
    queries = er.load_golden_set(str(golden))
    plan = _plan(tmp_path, _selection_rows(queries))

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
    golden = _golden(tmp_path, [1], domains={1: ["dom:ops@1"]})
    queries = er.load_golden_set(str(golden))
    plan = _plan(tmp_path, _selection_rows(queries))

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
    set. That split is the arm. The fresh run must also be byte-identical to
    the committed record — the record is the selector's output, not a table.
    """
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

    assert plan_path.read_bytes() == (
        SCOPE_RUNS / "arm3-selection-A.json"
    ).read_bytes()

    plan = er.load_scope_plan(str(plan_path), golden_rows)

    assert plan["rows"] == 25
    assert plan["abstentions"] == 6
    assert plan["members"][1] == "dom:reference@1"
    assert plan["members"][5] == "dom:reference@1"  # the measured wrong pick
    for index in (3, 12, 15, 16, 22, 24):
        assert plan["members"][index] is None


# ---- T8: golden-arm3.yaml and the rows digest ---------------------------


def test_golden_arm3_carries_the_selected_scope():
    oracle_rows = er.load_golden_set(str(FIXTURE / "golden.yaml"))
    arm3_rows = er.load_golden_set(str(FIXTURE / "golden-arm3.yaml"))
    selection = json.loads(
        (SCOPE_RUNS / "arm3-selection-A.json").read_text(encoding="utf-8")
    )

    assert [row["query"] for row in arm3_rows] == [
        row["query"] for row in oracle_rows
    ]
    assert [row["expect"] for row in arm3_rows] == [
        row["expect"] for row in oracle_rows
    ]
    assert [row["kind"] for row in arm3_rows] == [
        row["kind"] for row in oracle_rows
    ]
    for index, (arm3, record) in enumerate(
        zip(arm3_rows, selection["selections"]), start=1
    ):
        expected = (
            [record["chosen_member"]] if record["chosen_member"] else None
        )
        assert arm3["domains"] == expected, index

    assert _rows_digest(arm3_rows) == ROWS_SHA256


def test_arm3_payload_rows_digest_equals_every_other_arm():
    payload = json.loads(
        (SCOPE_RUNS / "arm3-A.json").read_text(encoding="utf-8")
    )
    assert payload["provenance"]["golden_set"]["rows_sha256"] == ROWS_SHA256


def test_arm3_payload_records_the_selection_file_digest():
    payload = json.loads(
        (SCOPE_RUNS / "arm3-A.json").read_text(encoding="utf-8")
    )
    plan = payload["provenance"]["scope"]["plan"]
    assert plan["sha256"] == _digest(SCOPE_RUNS / "arm3-selection-A.json")
    assert plan["weighting"] == "A"
    assert plan["abstentions"] == 6
