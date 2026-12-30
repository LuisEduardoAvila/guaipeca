"""Arm 4 — the iterative navigation loop (#287 T10).

What is proven here, and why each proof exists:

* the loop's clean path costs two calls and delivers the scoped rank-1;
* the four bindings each **bind**, not merely exist: ``max_calls`` stops a
  repeating refine cycle at the cap, the terminal widen step has no successor,
  the character budget truncates a delivery and turns it into a ``delivery``
  miss, and the no-progress rule stops a refine that returns the same document
  set — with a companion test that shows the same loop **does not stop** when
  the rule is disabled (the stub raises after 50 calls);
* the trace carries cumulative counters that only move forward and reconcile
  with the summary (``cum_chars`` equals the sum of per-step fetched chars);
* every miss in the committed 25-query run is attributed to exactly one of the
  five stages, and the stage counts sum to the miss count;
* the three-query CI smoke subset — driven through
  ``GuaipecaMCPServer._handle_tool_call``, as ``test_navigation_workflow.py``
  does — reproduces the committed trace's steps for those indices.

The stubs are deterministic and make no network call. The smoke test builds a
local FAISS index over the fixture corpus and uses the cached embedder, exactly
like the existing navigation test.
"""

from __future__ import annotations

import itertools
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

import run_navigation as rn

SCOPE_RUNS = ROOT / "benchmarks" / "scope-runs"
COMMITTED_RUN = SCOPE_RUNS / "arm4-run.json"
COMMITTED_TRACE = SCOPE_RUNS / "arm4-trace.jsonl"
FIXTURE = ROOT / "benchmarks" / "fixture"
CORPUS = FIXTURE / "corpus"
OVERRIDE = SCOPE_RUNS / "domains.override.yaml"

# The committed run is a record. If either file moves, the test says so before
# a reader quotes a stale number; regenerating the run is a deliberate act that
# updates these two constants with it.
ARM4_RUN_SHA256 = (
    "d02f823f42c919a92bf9ea42dfd8a717b14d93d9f9ddb9316bcebebaf0059122"
)
ARM4_TRACE_SHA256 = (
    "9b799809127ef2e13c763f5c069b13293a46ef5ff41355e043d7fe8a5d9ec7af"
)


# ---------------------------------------------------------------------------
# Stub tool surface
# ---------------------------------------------------------------------------


def row(filename: str, score: float = 1.0, chunk_id: str | None = None) -> dict:
    return {
        "filename": filename,
        "source_path": f"/corpus/{filename}",
        "chunk_id": chunk_id or f"c:{filename}",
        "score": score,
    }


class StubTools:
    """A deterministic ``MCPTools`` stand-in.

    ``search`` receives ``(call_number, domains)`` and returns the result rows.
    ``toc`` receives the document argument. ``texts`` maps chunk ids to text.
    """

    def __init__(self, search, toc=None, texts=None):
        self._search = search
        self._toc = toc or (
            lambda document: {
                "title": "Document",
                "heading": "",
                "children": [],
                "structured": True,
            }
        )
        self._texts = texts or {}
        self.search_calls = 0
        self.calls: list[tuple] = []

    def search(self, query, top_k, domains=None):
        self.search_calls += 1
        scope = tuple(domains) if domains else None
        self.calls.append(("search", scope))
        return {"results": list(self._search(self.search_calls, scope))}

    def get_toc(self, document=None):
        self.calls.append(("get_toc", document))
        return self._toc(document)

    def get_chunk(self, chunk_id):
        return {"text": self._texts.get(chunk_id, "x" * 10)}


DOC_MEMBER = {"a.md": "m1", "b.md": "m2", "c.md": "m1", "d.md": "m2"}


def run_stub(*, search, expect=("a.md",), toc=None, texts=None,
             selector=None, **kwargs):
    tools = StubTools(search, toc=toc, texts=texts)
    return rn.run_query(
        tools=tools,
        query_idx=1,
        query="stub query",
        expect=list(expect),
        doc_member=DOC_MEMBER,
        selector=selector,
        corpus="stub-corpus",
        **kwargs,
    ), tools


# ---------------------------------------------------------------------------
# The clean path and the trace
# ---------------------------------------------------------------------------


def test_a_clean_accept_costs_two_calls_and_delivers():
    def search(call, scope):
        if scope is None:
            return [row("a.md", 0.9), row("b.md", 0.5)]
        return [row("a.md", 0.9), row("b.md", 0.2)]

    (steps, summary), _ = run_stub(search=search)
    assert summary["stop_reason"] == "accepted"
    assert summary["cum_call"] == 2
    assert summary["final_kind"] == "scoped"
    assert summary["final_rank"] == 1
    assert summary["delivery_hit"] is True
    assert summary["hit"] is True
    assert summary["attribution"] is None
    assert [step["tool"] for step in steps] == ["search", "select", "search", "deliver"]


def test_the_trace_carries_cumulative_counters():
    def search(call, scope):
        if scope is None:
            return [row("a.md", 0.9), row("b.md", 0.5)]
        return [row("a.md", 0.9)]

    (steps, summary), _ = run_stub(search=search)
    assert [step["cum_call"] for step in steps] == [1, 1, 2, 2]
    assert [step["cum_inspections"] for step in steps] == [0, 0, 0, 0]
    assert [step["cum_chars"] for step in steps] == [20, 20, 30, 30]
    assert steps[-1]["delivered_chars"] == 10
    assert steps[-1]["cum_chars"] == 30
    fetched = sum(
        step["delivered_chars"] for step in steps if step["tool"] != "deliver"
    )
    assert fetched == summary["cum_chars"] == 30


# ---------------------------------------------------------------------------
# Binding 1: max_calls
# ---------------------------------------------------------------------------


def test_max_calls_stops_a_repeating_refine_cycle_at_six():
    def search(call, scope):
        if scope is None and call == 1:
            return [row("a.md", 0.9), row("b.md", 0.5)]
        if scope == ("m1",) and call == 2:
            return [row("c.md", 0.8)]
        # Each refine returns a new document set so no-progress cannot fire.
        return [row(f"r{call}.md", 0.8)]

    (steps, summary), _ = run_stub(
        search=search, max_calls=6, refine_attempts=itertools.repeat("m2")
    )
    assert summary["stop_reason"] == "budget"
    assert summary["cum_call"] == 6
    assert all(step["cum_call"] <= 6 for step in steps)
    assert [step["decision"] for step in steps if step["tool"] == "search"] == [
        "discover",
        "scoped",
        "refine",
        "refine",
    ]


# ---------------------------------------------------------------------------
# Binding 2: the terminal widening step
# ---------------------------------------------------------------------------


def test_the_terminal_widen_step_has_no_successor():
    def search(call, scope):
        if scope is None and call == 1:
            return [row("a.md", 0.9)]
        if scope == ("m1",) and call == 2:
            return [row("c.md", 0.8)]
        return [row("a.md", 0.4)]

    (steps, summary), _ = run_stub(search=search)
    assert summary["stop_reason"] == "widened"
    assert summary["final_kind"] == "widen"
    searches = [step for step in steps if step["tool"] == "search"]
    assert searches[-1]["decision"] == "widen"
    widen_index = steps.index(searches[-1])
    assert [step["tool"] for step in steps[widen_index + 1:]] == ["deliver"]


# ---------------------------------------------------------------------------
# Binding 3: the shared 8,000-char delivery budget
# ---------------------------------------------------------------------------


def test_the_budget_truncates_the_delivery_and_attributes_it():
    big = "x" * 120
    texts = {"c:big.md": big}

    def search(call, scope):
        if scope is None:
            return [row("big.md", 0.9, chunk_id="c:big.md")]
        return [row("big.md", 0.9, chunk_id="c:big.md")]

    (steps, summary), _ = run_stub(
        search=search, expect=("big.md",), texts=texts, budget_chars=100
    )
    assert summary["final_rank"] == 1
    assert summary["delivery_hit"] is False
    assert summary["miss"] is True
    assert summary["attribution"] == "delivery"
    assert summary["delivery_truncated"] is True
    assert summary["final_delivery_chars"] == 0
    assert summary["final_delivery_chars"] <= 100
    assert steps[-1]["truncated"] is True


# ---------------------------------------------------------------------------
# Binding 4: the no-progress test
# ---------------------------------------------------------------------------


def test_no_progress_stops_a_repeated_refine():
    def search(call, scope):
        if scope is None and call == 1:
            return [row("a.md", 0.9), row("b.md", 0.5)]
        if scope == ("m1",) and call == 2:
            return [row("c.md", 0.8)]
        # The refine returns exactly the scoped document set: no progress.
        return [row("c.md", 0.8)]

    (steps, summary), _ = run_stub(
        search=search, expect=("b.md",), refine_attempts=itertools.repeat("m2")
    )
    assert summary["stop_reason"] == "no_progress"
    assert summary["final_kind"] == "refine"
    assert summary["cum_call"] == 5
    assert steps[-2]["decision"] == "refine"
    assert steps[-2]["stop_reason"] == "no_progress"


def test_without_no_progress_the_repeated_refine_does_not_stop_on_its_own():
    calls = {"n": 0}

    def search(call, scope):
        if scope is None and call == 1:
            return [row("a.md", 0.9), row("b.md", 0.5)]
        if scope == ("m1",) and call == 2:
            return [row("c.md", 0.8)]
        calls["n"] += 1
        if calls["n"] > 50:
            raise RuntimeError("still looping after 50 refine calls")
        return [row("c.md", 0.8)]

    # The rule is disabled and the call cap is set beyond the stub's guard: if
    # the rule were not load-bearing, this loop would keep refining forever.
    with pytest.raises(RuntimeError, match="still looping"):
        run_stub(
            search=search,
            expect=("b.md",),
            no_progress=False,
            max_calls=10_000,
            refine_attempts=itertools.repeat("m2"),
        )
    assert calls["n"] == 51


# ---------------------------------------------------------------------------
# Selection and attribution
# ---------------------------------------------------------------------------


def test_a_wrong_scope_that_the_refine_rescues_is_not_a_miss():
    selector = lambda query: {"chosen_member": "m1"}

    def search(call, scope):
        if scope is None:
            return [row("a.md", 0.9), row("b.md", 0.5)]
        if scope == ("m1",):
            return [row("c.md", 0.8)]
        return [row("b.md", 0.9)]

    (_, summary), _ = run_stub(
        search=search, expect=("b.md",), selector=selector,
        refine_attempts=["m2"],
    )
    assert summary["selected_member"] == "m1"
    assert summary["expected_member"] == "m2"
    assert summary["member_matches_expect"] is False
    assert summary["stop_reason"] == "accepted_refine"
    assert summary["final_rank"] == 1
    assert summary["hit"] is True
    assert summary["attribution"] is None


def test_attribution_sums_to_the_misses():
    def scope_miss(call, scope):
        if scope is None:
            return [row("a.md", 0.9), row("b.md", 0.5)]
        return [row("a.md", 0.9)]  # accepted, but b.md is never returned

    def retrieval_miss(call, scope):
        if scope is None:
            return [row("a.md", 0.9), row("c.md", 0.5)]
        return [row("c.md", 0.95), row("a.md", 0.8)]

    def delivery_miss(call, scope):
        if scope is None:
            return [row("b.md", 0.9, chunk_id="c:big.md")]
        return [row("b.md", 0.9, chunk_id="c:big.md")]

    selector = lambda query: {"chosen_member": "m1"}
    records = []
    trace = []
    for expect, search, kwargs in (
        (("b.md",), scope_miss, {"selector": selector}),
        (("a.md",), retrieval_miss, {}),
        (("b.md",), delivery_miss, {"texts": {"c:big.md": "x" * 120},
                                     "budget_chars": 100}),
    ):
        steps, summary = run_stub(search=search, expect=expect, **kwargs)[0]
        records.append(summary)
        trace.extend(steps)
    aggregate = rn.aggregate(records, trace)
    assert aggregate["misses"] == 3
    assert aggregate["attribution"]["sum"] == 3
    assert aggregate["attribution"]["scope_selection"] == 1
    assert aggregate["attribution"]["retrieval"] == 1
    assert aggregate["attribution"]["delivery"] == 1
    assert aggregate["attribution"]["discovery"] == 0
    assert aggregate["attribution"]["answering"] == 0


# ---------------------------------------------------------------------------
# The committed run
# ---------------------------------------------------------------------------


def _load_committed():
    if not COMMITTED_RUN.is_file():
        pytest.fail(f"missing arm-4 payload: {COMMITTED_RUN}")
    return json.loads(COMMITTED_RUN.read_text(encoding="utf-8"))


def test_the_committed_arm4_payloads_are_pinned():
    import hashlib

    assert hashlib.sha256(COMMITTED_RUN.read_bytes()).hexdigest() == ARM4_RUN_SHA256
    assert (
        hashlib.sha256(COMMITTED_TRACE.read_bytes()).hexdigest()
        == ARM4_TRACE_SHA256
    )


def test_the_committed_run_attributes_every_miss_once():
    payload = _load_committed()
    records = payload["per_query"]
    aggregate = payload["aggregate"]
    miss_indices = [r["query_idx"] for r in records if r["miss"]]
    assert len(miss_indices) == aggregate["misses"]
    assert aggregate["attribution"]["sum"] == aggregate["misses"]
    for stage in rn.STAGES:
        assert aggregate["attribution"][stage] == sum(
            1 for r in records if r["attribution"] == stage
        )
        assert aggregate["attribution"]["queries"][stage] == [
            r["query_idx"] for r in records if r["attribution"] == stage
        ]
    for record in records:
        assert (record["attribution"] is not None) == record["miss"]
        if record["miss"]:
            assert record["attribution"] in rn.STAGES


def test_the_committed_run_never_exceeds_the_bindings():
    payload = _load_committed()
    loop = payload["loop"]
    records = payload["per_query"]
    aggregate = payload["aggregate"]
    assert sum(aggregate["stop_reasons"].values()) == aggregate["n"]
    assert aggregate["hit@1"] == round(aggregate["hits"] / aggregate["n"], 3)
    assert aggregate["calls"]["min"] >= 2  # this fixture always has a scope signal
    for record in records:
        assert record["cum_call"] <= loop["max_calls"]
        assert record["cum_inspections"] <= loop["max_inspections"]
        assert record["final_delivery_chars"] <= loop["budget_chars"]
        assert record["stop_reason"] in {
            "accepted", "accepted_refine", "inspection_confirmed",
            "widened", "no_progress", "budget", "no_scope_signal",
        }


def test_the_committed_trace_counters_reconcile_with_the_summary():
    payload = _load_committed()
    lines = [
        json.loads(line)
        for line in COMMITTED_TRACE.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert payload["provenance"]["trace_sha256"] == rn.sha256_text(
        "\n".join(
            json.dumps(line, sort_keys=True, ensure_ascii=False)
            for line in lines
        ) + "\n"
    )
    by_query: dict[int, list[dict]] = {}
    for line in lines:
        by_query.setdefault(line["query_idx"], []).append(line)
    for record in payload["per_query"]:
        steps = by_query[record["query_idx"]]
        assert steps[-1]["tool"] == "deliver"
        assert steps[-1]["stop_reason"] == record["stop_reason"]
        assert steps[-1]["delivered_chars"] == record["final_delivery_chars"]
        assert steps[-1]["cum_call"] == record["cum_call"]
        assert steps[-1]["cum_inspections"] == record["cum_inspections"]
        assert steps[-1]["cum_chars"] == record["cum_chars"]
        fetched = sum(
            step["delivered_chars"] for step in steps if step["tool"] != "deliver"
        )
        assert fetched == record["cum_chars"]
        calls = [step["cum_call"] for step in steps]
        chars = [step["cum_chars"] for step in steps]
        assert calls == sorted(calls)
        assert chars == sorted(chars)
        search_steps = [step for step in steps if step["tool"] == "search"]
        assert search_steps[0]["decision"] == "discover"
        assert len({step["step"] for step in steps}) == len(steps)


# ---------------------------------------------------------------------------
# The CI smoke subset, through the MCP surface
# ---------------------------------------------------------------------------


def _smoke_server(tmp_path: Path):
    import yaml

    from guaipeca.config import GuaipecaConfig
    from guaipeca.mcp_server import GuaipecaMCPServer

    config = GuaipecaConfig.from_yaml(str(FIXTURE / "config.yaml"))
    config.indexing.data_dir = str(tmp_path / "data")
    config.corpora[0].path = str(CORPUS.resolve())
    raw = yaml.safe_load(OVERRIDE.read_text(encoding="utf-8"))
    documents = {
        str(Path(key).resolve()): value
        for key, value in raw["documents"].items()
    }
    target = (
        tmp_path / "data" / "corpora" / "benchmark-docs" / "domains.override.yaml"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        yaml.safe_dump(
            {"taxonomy_version": raw["taxonomy_version"], "documents": documents},
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    server = GuaipecaMCPServer(config)
    stats = server.searcher.index_corpus("benchmark-docs", force=True)
    assert stats.get("files_indexed") == 8
    assert stats.get("chunks_created") == 27
    return server


def test_the_three_query_smoke_subset_reproduces_the_committed_trace(tmp_path):
    import eval_retrieval as er
    import select_scope

    server = _smoke_server(tmp_path)
    tools = rn.MCPTools(server, "benchmark-docs")
    rationale = rn.load_rationale()
    doc_member = rn.document_members(rationale)
    queries = er.load_golden_set(str(FIXTURE / "golden.yaml"))
    subset = (1, 19, 22)

    live = [
        json.loads(line)
        for line in COMMITTED_TRACE.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    for index in subset:
        row = queries[index - 1]
        steps, summary = rn.run_query(
            tools=tools,
            query_idx=index,
            query=row["query"],
            expect=list(row["expect"]),
            doc_member=doc_member,
            selector=lambda q: select_scope.select(q, rationale),
            corpus="benchmark-docs",
        )
        expected = [line for line in live if line["query_idx"] == index]
        comparable = ("tool", "returned_documents", "returned_rank1",
                      "decision", "stop_reason", "cum_call",
                      "cum_inspections", "delivered_chars")
        assert [
            {key: step[key] for key in comparable} for step in steps
        ] == [
            {key: line[key] for key in comparable} for line in expected
        ]
        committed = next(
            record
            for record in _load_committed()["per_query"]
            if record["query_idx"] == index
        )
        assert summary["stop_reason"] == committed["stop_reason"]
        assert summary["final_rank"] == committed["final_rank"]
        assert summary["cum_call"] == committed["cum_call"]
