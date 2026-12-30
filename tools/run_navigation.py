#!/usr/bin/env python3
"""Arm 4 — the iterative discover -> inspect -> scoped-retrieve -> refine loop (#287).

What this tool is
-----------------
Arm 4 asks whether an agent that *navigates* before it answers can beat a flat
one-call retrieval on answerability per call. This runner is the instrument:
a deterministic loop over the fixture corpus, driven through the MCP tool
surface (``GuaipecaMCPServer._handle_tool_call``), writing one JSONL record per
step and one summary record per query. It uses no model; every stop is a
function of a tool response.

The loop, per query
-------------------
1. **discover** — ``search(query, top_k)`` unscoped. One call.
2. **select**   — map each returned document to its taxonomy member through
   ``domains.rationale.yaml`` (a local join, no call), pick the member holding
   the most distinct delivered candidates; on a tie, use ``select_scope``'s
   lexical choice when it is one of the tied members, else the member of the
   best-ranked candidate.
3. **scoped**   — ``search(query, domains=[member])``. One call. Accept when
   the scoped rank-1 document is one of the discovered candidates **and** its
   document-level score margin is at least ``--margin-min``.
4. **inspect**  — when not accepted, ``get_toc(document=rank1)``; a query token
   appearing in a heading accepts the scoped delivery. Otherwise
   ``get_toc(corpus)`` lists the sibling set. One call each, counted as
   inspections.
5. **refine**   — ``search(query, domains=[runner_up_member])`` when a second
   member has candidates. The refine phase applies the **no-progress** rule.
6. **widen**    — ``search(query, top_k)`` unscoped. **Terminal**: there is no
   edge from here back to step 1, so the state machine is acyclic.

An optional **discovery-stop** policy (``--discovery-stop``) stops after step 1
when the discovery rank-1 is the expected document. It is oracle-assisted — it
uses ``expect`` to choose where to stop — and exists to measure the plan's
"cheaper arm at equal answerability" configuration.

Terminators and guards
----------------------
* ``--max-calls`` (default 6): a hard per-query call budget. Exhaustion is a
  recorded ``stop_reason: "budget"`` with the current best delivery.
* The **terminal widening step** (step 6): the only edge out of the loop is
  forward; ``stop_reason: "widened"`` is final. With ``max_calls`` it is one of
  the loop's two real terminators.
* ``--budget-chars`` (default 8000, the harness's answerer budget): the
  delivered context — the final retrieval plus the TOC notes the agent kept —
  is truncated to whole chunks that fit. Inspection is therefore never free.
* The **no-progress test**: a non-terminal retrieval step whose document set
  equals the previous retrieval's set stops the loop with
  ``stop_reason: "no_progress"``. The terminal widen step is exempt because it
  cannot loop. This is a guard on a single refine step, not the loop's
  terminator: the shipped refine list is ``[...][:1]``, so at most one refine
  runs per query and the rule cannot cycle here.

Cost and delivery are separate counters
---------------------------------------
``cum_call`` / ``cum_inspections`` / ``cum_chars`` count what the loop spent:
MCP tool calls, TOC inspections and total fetched characters. ``delivered_chars``
on a step is that step's fetched text; on the synthetic final ``deliver`` step
it is the delivered context size. ``cum_chars`` may exceed ``--budget-chars``
because navigation fetches and discards; the *delivery* never exceeds it.

Usage
-----
    python3 tools/run_navigation.py --config benchmarks/fixture/config.yaml \
        --queries benchmarks/fixture/golden.yaml --corpus benchmark-docs \
        --data-dir /tmp/arm4-data --reindex \
        --out-jsonl benchmarks/scope-runs/arm4-trace.jsonl \
        --out-json benchmarks/scope-runs/arm4-run.json

Run it from the repository root: the fixture config's corpus path is relative
(``./benchmarks/fixture/corpus``) and the committed override's keys are the
same relative paths, so the two only agree from there. The runner installs
``benchmarks/scope-runs/domains.override.yaml`` under the data dir because the
taxonomy alone assigns no document; ``--no-override`` skips that and leaves
scoped searches empty.

The run is reproducible except for ``latency_ms`` and the summary's
``generated_at``. Tests compare traces after dropping those fields.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import time
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE = REPO_ROOT / "benchmarks" / "fixture"
RATIONALE_PATH = FIXTURE / "domains.rationale.yaml"
DEFAULT_OVERRIDE = REPO_ROOT / "benchmarks" / "scope-runs" / "domains.override.yaml"

DEFAULT_MAX_CALLS = 6
DEFAULT_MAX_INSPECTIONS = 3
DEFAULT_TOP_K = 5
DEFAULT_MARGIN_MIN = 0.05

STAGES = (
    "discovery",
    "scope_selection",
    "loop_loss",
    "retrieval",
    "delivery",
    "answering",
)


class ToolError(RuntimeError):
    """An MCP tool returned ``isError``; the fixture run must stop loudly."""


class StopLoop(Exception):
    """Stop the current query with a recorded ``stop_reason``."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


# ---------------------------------------------------------------------------
# The tool surface
# ---------------------------------------------------------------------------


class MCPTools:
    """The three tools the loop uses, through ``_handle_tool_call``.

    A wrapper rather than a direct ``Searcher`` call on purpose: the trace is
    then a record of the same requests a real MCP client would send, and the
    smoke test can drive the identical runner.
    """

    def __init__(self, server, corpus: str):
        self.server = server
        self.corpus = corpus

    @staticmethod
    def _body(response: dict) -> dict:
        if response.get("isError"):
            text = response.get("content", [{}])[0].get("text", "tool error")
            raise ToolError(text)
        content = response.get("content") or []
        if not content:
            raise ToolError("empty MCP content")
        return json.loads(content[0]["text"])

    def _call(self, name: str, arguments: dict) -> dict:
        return self._body(
            self.server._handle_tool_call({"name": name, "arguments": arguments})
        )

    def search(self, query: str, top_k: int, domains: list[str] | None = None) -> dict:
        arguments: dict[str, Any] = {
            "query": query,
            "top_k": top_k,
            "return_mode": "chunks",
            "hybrid": True,
        }
        if domains is not None:
            arguments["domains"] = domains
        return self._call("search", arguments)

    def get_toc(self, document: str | None = None) -> dict:
        arguments: dict[str, Any] = {"corpus": self.corpus}
        if document is not None:
            arguments["document"] = document
        return self._call("get_toc", arguments)

    def get_chunk(self, chunk_id: str) -> dict:
        return self._call("get_chunk", {"chunk_id": chunk_id})


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def unique_documents(results: Sequence[dict]) -> list[str]:
    """Distinct document filenames in delivered order."""
    seen: set[str] = set()
    ordered: list[str] = []
    for result in results:
        name = result.get("filename")
        if name and name not in seen:
            seen.add(name)
            ordered.append(name)
    return ordered


def heading_tokens(tree: dict | None) -> set[str]:
    """Every heading token in a TOC tree (nested), tokenised like the selector."""
    import select_scope

    tokens: set[str] = set()

    def walk(node: dict) -> None:
        heading = node.get("heading") or ""
        title = node.get("title") or ""
        tokens.update(select_scope.tokenize(heading))
        tokens.update(select_scope.tokenize(title))
        for child in node.get("children") or []:
            if isinstance(child, dict):
                walk(child)

    if isinstance(tree, dict):
        walk(tree)
    return tokens


def document_margin(results: Sequence[dict]) -> float | None:
    """Top result's score minus the best score of a *different* document.

    Chunk-level margins understate a clear document win: two chunks of the same
    document occupy ranks 1 and 2 and make the raw gap look small. The loop's
    acceptance asks whether the *document* is clear, so the margin is measured
    between documents.
    """
    if not results:
        return None
    top = results[0]
    top_doc = top.get("filename")
    for result in results[1:]:
        if result.get("filename") != top_doc:
            return float(top.get("score", 0.0)) - float(result.get("score", 0.0))
    return float(top.get("score", 0.0))


def delivery_prefix(sizes: Sequence[int], remaining: int) -> int:
    """How many leading whole chunks fit in ``remaining`` characters."""
    if remaining <= 0:
        return 0
    used = 0
    for index, size in enumerate(sizes):
        if used + size > remaining:
            return index
        used += size
    return len(sizes)


# ---------------------------------------------------------------------------
# One query
# ---------------------------------------------------------------------------


def run_query(
    *,
    tools: Any,
    query_idx: int,
    query: str,
    expect: list[str],
    doc_member: dict[str, str],
    selector: Callable[[str], dict] | None,
    corpus: str,
    max_calls: int = DEFAULT_MAX_CALLS,
    max_inspections: int = DEFAULT_MAX_INSPECTIONS,
    budget_chars: int = 8000,
    top_k: int = DEFAULT_TOP_K,
    margin_min: float = DEFAULT_MARGIN_MIN,
    no_progress: bool = True,
    discovery_stop: bool = False,
    refine_attempts: Iterable[str] | None = None,
) -> tuple[list[dict], dict]:
    """Run the loop for one query; return (trace steps, summary record)."""
    steps: list[dict] = []
    calls = 0
    inspections = 0
    fetched = 0
    chunk_chars: dict[str, int] = {}

    def chunk_size(result: dict) -> int:
        chunk_id = result.get("chunk_id")
        if not chunk_id:
            return 0
        if chunk_id not in chunk_chars:
            body = tools.get_chunk(chunk_id)
            text = body.get("text") or ""
            chunk_chars[chunk_id] = len(text)
        return chunk_chars[chunk_id]

    def fetch_chars(results: Sequence[dict]) -> int:
        return sum(chunk_size(result) for result in results)

    def emit(
        *,
        tool: str,
        args: dict,
        scope: list[str] | None,
        documents: list[str],
        rank1: str | None,
        delivered: int,
        decision: str,
        stop_reason: str | None = None,
        extra: dict | None = None,
    ) -> dict:
        nonlocal calls, inspections, fetched
        record = {
            "query_idx": query_idx,
            "step": len(steps) + 1,
            "tool": tool,
            "args": args,
            "args_sha256": sha256_text(
                json.dumps(args, sort_keys=True, ensure_ascii=False)
            ),
            "scope": scope,
            "returned_documents": documents,
            "returned_rank1": rank1,
            "delivered_chars": delivered,
            "cum_call": calls,
            "cum_inspections": inspections,
            "cum_chars": fetched,
            "decision": decision,
            "stop_reason": stop_reason,
            "latency_ms": 0,
        }
        if extra:
            record.update(extra)
        steps.append(record)
        return record

    def search(scope: list[str] | None, decision: str) -> list[dict]:
        nonlocal calls, fetched
        if calls >= max_calls:
            raise StopLoop("budget")
        started = time.perf_counter()
        response = tools.search(query, top_k, domains=scope)
        elapsed = round((time.perf_counter() - started) * 1000, 3)
        calls += 1
        results = list(response.get("results") or [])
        chars = fetch_chars(results)
        fetched += chars
        documents = unique_documents(results)
        record = emit(
            tool="search",
            args={
                "query_sha256": sha256_text(query),
                "top_k": top_k,
                "domains": scope,
            },
            scope=scope,
            documents=documents,
            rank1=documents[0] if documents else None,
            delivered=chars,
            decision=decision,
        )
        record["latency_ms"] = elapsed
        return results

    def inspect(document: str | None, decision: str) -> dict:
        nonlocal calls, inspections, fetched
        if calls >= max_calls or inspections >= max_inspections:
            raise StopLoop("budget")
        started = time.perf_counter()
        response = tools.get_toc(document=document)
        elapsed = round((time.perf_counter() - started) * 1000, 3)
        calls += 1
        inspections += 1
        text = json.dumps(response, sort_keys=True, ensure_ascii=False)
        fetched += len(text)
        record = emit(
            tool="get_toc",
            args={"corpus": corpus, "document": document},
            scope=None,
            documents=[
                row.get("filename") for row in response.get("documents", [])
            ]
            if isinstance(response.get("documents"), list)
            else [],
            rank1=None,
            delivered=len(text),
            decision=decision,
        )
        record["latency_ms"] = elapsed
        return response

    best_results: list[dict] = []
    best_kind = "discovery"
    best_member: str | None = None
    selected_member: str | None = None
    selected_by: str | None = None
    select_score: dict | None = None
    stop_reason = "exhausted"

    try:
        # 1. discover -----------------------------------------------------
        discovered = search(None, "discover")
        best_results = discovered
        best_kind = "discovery"
        discovered_docs = unique_documents(discovered)

        # Optional oracle-assisted discovery stop: the plan's cheaper-arm
        # configuration. It uses ``expect`` to decide where to stop, so it is
        # a measurement of the configuration's ceiling, not an online policy.
        if discovery_stop and discovered_docs and discovered_docs[0] in expect:
            steps[-1]["discovery_stop"] = True
            stop_reason = "discovery_stop"
            raise StopLoop(stop_reason)

        # 2. select -------------------------------------------------------
        import select_scope

        counts: dict[str, int] = {}
        first_position: dict[str, int] = {}
        for position, result in enumerate(discovered):
            document = result.get("filename")
            member = doc_member.get(document)
            if member is None:
                continue
            if document not in first_position:
                counts[member] = counts.get(member, 0) + 1
                first_position[document] = position
        if counts:
            highest = max(counts.values())
            tied = sorted(m for m, count in counts.items() if count == highest)
            if len(tied) == 1:
                selected_member = tied[0]
                selected_by = "count"
            else:
                chosen = None
                if selector is not None:
                    select_score = selector(query)
                    # The plan's tie-break is the lexical cue score, not "the
                    # cue score if it happens to agree with the tied set": on
                    # a tie the second signal decides, and it may name a member
                    # outside the tie. Only an abstaining selector falls back
                    # to the best-ranked tied candidate.
                    chosen = select_score.get("chosen_member")
                if chosen is not None:
                    selected_member = chosen
                    selected_by = "tie_selector"
                else:
                    selected_member = min(
                        tied,
                        key=lambda m: min(
                            pos
                            for document, pos in first_position.items()
                            if doc_member.get(document) == m
                        ),
                    )
                    selected_by = "tie_rank"
        else:
            selected_by = "no_signal"

        emit(
            tool="select",
            args={
                "query_sha256": sha256_text(query),
                "candidate_counts": counts,
            },
            scope=[selected_member] if selected_member else None,
            documents=[],
            rank1=None,
            delivered=0,
            decision="pick" if selected_member else "abstain",
            extra={
                "selection": {
                    "member": selected_member,
                    "by": selected_by,
                    "counts": counts,
                    "selector_member": (
                        select_score.get("chosen_member") if select_score else None
                    ),
                }
            },
        )

        if selected_member is None:
            stop_reason = "no_scope_signal"
            raise StopLoop(stop_reason)

        # 3. scoped -------------------------------------------------------
        scoped = search([selected_member], "scoped")
        best_results = scoped
        best_kind = "scoped"
        best_member = selected_member
        scoped_docs = unique_documents(scoped)
        accept_margin = document_margin(scoped)
        accepted = bool(
            scoped
            and scoped[0].get("filename") in discovered_docs
            and accept_margin is not None
            and accept_margin >= margin_min
        )
        steps[-1]["accept"] = {
            "rank1_in_discovered": bool(
                scoped and scoped[0].get("filename") in discovered_docs
            ),
            "margin": accept_margin,
            "margin_min": margin_min,
            "accepted": accepted,
        }
        if accepted:
            stop_reason = "accepted"
            raise StopLoop(stop_reason)

        # 4. inspect ------------------------------------------------------
        rank1 = scoped[0] if scoped else None
        if rank1 is not None and rank1.get("source_path"):
            doc_toc = inspect(rank1["source_path"], "inspect_document")
            query_tokens = set(select_scope.tokenize(query))
            overlap = sorted(query_tokens & heading_tokens(doc_toc))
            steps[-1]["heading_overlap"] = overlap
            if overlap:
                stop_reason = "inspection_confirmed"
                raise StopLoop(stop_reason)
        else:
            overlap = []

        inspect(None, "inspect_corpus")

        # 5. refine -------------------------------------------------------
        previous = scoped_docs
        if refine_attempts is None:
            attempts: Iterable[str] = [
                member
                for member in sorted(counts, key=lambda m: (-counts[m], m))
                if member != selected_member
            ][:1]
        else:
            # A caller may pass an unbounded iterator (the no-progress test
            # does); it must stay lazy or ``list()`` would be the loop.
            attempts = refine_attempts
        for attempt_member in attempts:
            if calls >= max_calls:
                raise StopLoop("budget")
            refined = search([attempt_member], "refine")
            refined_docs = unique_documents(refined)
            if no_progress and refined_docs == previous:
                stop_reason = "no_progress"
                best_results = refined
                best_kind = "refine"
                best_member = attempt_member
                raise StopLoop(stop_reason)
            previous = refined_docs
            best_results = refined
            best_kind = "refine"
            best_member = attempt_member
            refined_margin = document_margin(refined)
            accepted = bool(
                refined
                and refined[0].get("filename") in discovered_docs
                and refined_margin is not None
                and refined_margin >= margin_min
            )
            steps[-1]["accept"] = {
                "rank1_in_discovered": bool(
                    refined and refined[0].get("filename") in discovered_docs
                ),
                "margin": refined_margin,
                "margin_min": margin_min,
                "accepted": accepted,
            }
            if accepted:
                stop_reason = "accepted_refine"
                raise StopLoop(stop_reason)

        # 6. widen (terminal) --------------------------------------------
        widened = search(None, "widen")
        best_results = widened
        best_kind = "widen"
        best_member = None
        stop_reason = "widened"
        raise StopLoop(stop_reason)
    except StopLoop as stop:
        stop_reason = stop.reason
        # Record the reason on the step that stopped the loop as well as on
        # the synthetic delivery line the finaliser appends.
        if steps and steps[-1]["tool"] != "deliver":
            steps[-1]["stop_reason"] = stop_reason

    # ------------------------------------------------------------------
    # Finalise: the delivered context, the rank, the attribution
    # ------------------------------------------------------------------
    sizes = [chunk_size(result) for result in best_results]
    has_text = [size > 0 for size in sizes]
    inspection_chars = sum(
        step["delivered_chars"] for step in steps if step["tool"] == "get_toc"
    )
    remaining = budget_chars - inspection_chars
    fitted = delivery_prefix(sizes, remaining)
    delivered_results = best_results[:fitted]
    delivered_chars = sum(sizes[:fitted])
    truncated = fitted < len(best_results)

    # The delivery test mirrors eval_retrieval.budget_walk: the expected
    # evidence is delivered iff every chunk through its first appearance fits
    # the remaining budget and carries text.
    rank = _first_hit_rank(best_results, expect)
    delivered_rank = _first_hit_rank(delivered_results, expect)
    delivery_hit = False
    if rank is not None and remaining >= 1:
        delivery_hit = (
            all(has_text[:rank])
            and sum(sizes[:rank]) <= remaining
        )

    hit = bool(rank == 1 and delivery_hit)
    miss = not hit

    expected_member = doc_member.get(expect[0]) if expect else None
    member_matches = (
        None
        if selected_member is None or expected_member is None
        else selected_member == expected_member
    )
    # The member that produced the delivered retrieval. ``best_member`` is
    # None for the terminal unscoped widen (and for a discovery stop), which
    # has no member; the 2x2's member cell then follows the loop's selected
    # scope. This is what separates an accepted wrong-member refine (rows 12
    # and 25) from a terminal fallback to the unscoped baseline (rows 20-21).
    delivered_member = best_member
    delivered_member_matches = (
        None
        if delivered_member is None or expected_member is None
        else delivered_member == expected_member
    )
    matrix_member = (
        delivered_member if delivered_member is not None else selected_member
    )
    matrix_member_matches = (
        None
        if matrix_member is None or expected_member is None
        else matrix_member == expected_member
    )
    delivered_rank1 = (
        delivered_results[0].get("filename") if delivered_results else None
    )

    scoped_step = next(
        (
            step
            for step in steps
            if step["tool"] == "search" and step["decision"] == "scoped"
        ),
        None,
    )
    scoped_rank1 = scoped_step["returned_rank1"] if scoped_step else None
    scoped_rank1_is_expected = bool(scoped_step and scoped_rank1 in expect)

    attribution = None
    attribution_detail = None
    if miss:
        if expect and not any(name in discovered_docs for name in expect):
            attribution = "discovery"
            attribution_detail = "expected_not_in_discovery"
        elif (
            best_kind in {"scoped", "refine"}
            and selected_member is not None
            and expected_member is not None
            and selected_member != expected_member
        ):
            attribution = "scope_selection"
            attribution_detail = "selected_member_mismatch"
        elif (
            best_kind in {"refine", "widen"}
            and selected_member is not None
            and expected_member is not None
            and selected_member == expected_member
            and scoped_rank1_is_expected
        ):
            # A correct rank-1 was in hand at the scoped step and the loop's
            # own refine/widen replaced it. This is not a retrieval failure:
            # the plan defines retrieval as the expected document *not* being
            # rank 1 in the scoped step.
            attribution = "loop_loss"
            attribution_detail = (
                "scoped_rank1_replaced_by_refine"
                if best_kind == "refine"
                else "scoped_rank1_replaced_by_widen"
            )
        elif rank == 1 and not delivery_hit:
            attribution = "delivery"
            attribution_detail = "delivered_prefix_truncated"
        else:
            attribution = "retrieval"
            attribution_detail = (
                "scoped_rank1_hit_replaced"
                if scoped_rank1 in expect
                else "scoped_rank_gt1"
            )

    # The synthetic delivery record closes the trace: no call, no inspection,
    # the context the answerer would actually receive.
    emit(
        tool="deliver",
        args={
            "final_kind": best_kind,
            "budget_chars": budget_chars,
            "remaining_chars": max(remaining, 0),
            "results": len(best_results),
            "fitted": fitted,
        },
        scope=[selected_member] if selected_member else None,
        documents=unique_documents(delivered_results),
        rank1=(
            delivered_results[0].get("filename") if delivered_results else None
        ),
        delivered=delivered_chars,
        decision="deliver",
        stop_reason=stop_reason,
        extra={"truncated": truncated},
    )

    summary = {
        "query_idx": query_idx,
        "query": query,
        "expect": expect,
        "selected_member": selected_member,
        "selected_by": selected_by,
        "expected_member": expected_member,
        "member_matches_expect": member_matches,
        "stop_reason": stop_reason,
        "final_kind": best_kind,
        "delivered_member": delivered_member,
        "delivered_member_matches_expect": delivered_member_matches,
        "matrix_member": matrix_member,
        "matrix_member_matches_expect": matrix_member_matches,
        "delivered_rank1": delivered_rank1,
        "cum_call": calls,
        "cum_inspections": inspections,
        "cum_chars": fetched,
        "final_delivery_chars": delivered_chars,
        "delivery_truncated": truncated,
        "final_rank": rank,
        "delivered_rank": delivered_rank,
        "delivery_hit": delivery_hit,
        "scoped_rank1": scoped_rank1,
        "scoped_rank1_is_expected": scoped_rank1_is_expected,
        "hit": hit,
        "miss": miss,
        "attribution": attribution,
        "attribution_detail": attribution_detail,
        "steps": len(steps),
    }
    return steps, summary


def _first_hit_rank(results: Sequence[dict], expect: Sequence[str]) -> int | None:
    """1-based rank of the first result whose filename is expected."""
    wanted = set(expect)
    for index, result in enumerate(results, start=1):
        if result.get("filename") in wanted:
            return index
    return None


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------


def load_rationale(path: Path = RATIONALE_PATH) -> dict:
    import yaml

    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("documents"), dict):
        raise SystemExit(f"error: {path} has no 'documents' mapping")
    return data


def document_members(rationale: dict) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for document, entry in rationale["documents"].items():
        domains = entry.get("domains") or []
        if domains:
            mapping[document] = domains[0]
    return mapping


def aggregate(records: list[dict], trace_lines: list[dict]) -> dict:
    calls = [record["cum_call"] for record in records]
    inspections = [record["cum_inspections"] for record in records]
    fetched = [record["cum_chars"] for record in records]
    delivered = [record["final_delivery_chars"] for record in records]
    stop_reasons: dict[str, int] = {}
    for record in records:
        stop_reasons[record["stop_reason"]] = (
            stop_reasons.get(record["stop_reason"], 0) + 1
        )
    histogram: dict[str, int] = {}
    for value in calls:
        histogram[str(value)] = histogram.get(str(value), 0) + 1
    misses = sum(1 for record in records if record["miss"])
    stage_counts = {stage: 0 for stage in STAGES}
    for record in records:
        if record["attribution"]:
            stage_counts[record["attribution"]] += 1
    stage_queries = {
        stage: [
            record["query_idx"]
            for record in records
            if record["attribution"] == stage
        ]
        for stage in STAGES
    }

    def stats(values: list[int]) -> dict:
        if not values:
            return {"min": 0, "mean": 0.0, "max": 0}
        return {
            "min": min(values),
            "mean": round(sum(values) / len(values), 3),
            "max": max(values),
        }

    return {
        "n": len(records),
        "stop_reasons": stop_reasons,
        "calls": {**stats(calls), "histogram": histogram},
        "inspections": stats(inspections),
        "cum_chars": stats(fetched),
        "delivery_chars": stats(delivered),
        "hit@1": round(
            sum(1 for record in records if record["hit"]) / len(records), 3
        )
        if records
        else 0.0,
        "hits": sum(1 for record in records if record["hit"]),
        "misses": misses,
        "attribution": {
            **stage_counts,
            "sum": sum(stage_counts.values()),
            "queries": stage_queries,
        },
        "trace_lines": len(trace_lines),
    }


def build_server(config_path: str, data_dir: str | None, override: Path | None,
                 corpus: str, reindex: bool):
    from guaipeca.config import GuaipecaConfig
    from guaipeca.mcp_server import GuaipecaMCPServer

    config = GuaipecaConfig.from_yaml(config_path)
    if data_dir:
        config.indexing.data_dir = data_dir
    if override is not None:
        target = (
            Path(config.indexing.data_dir).expanduser()
            / "corpora"
            / corpus
            / "domains.override.yaml"
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists() or target.read_bytes() != override.read_bytes():
            shutil.copyfile(override, target)
    server = GuaipecaMCPServer(config)
    if corpus not in server.searcher.corpora:
        raise SystemExit(f"error: corpus {corpus!r} is not in the config")
    stats = server.searcher.index_corpus(corpus_name=corpus, force=reindex)
    error = stats.get("error") if isinstance(stats, dict) else None
    if error:
        raise SystemExit(f"error: indexing {corpus!r} failed: {error}")
    return server, config, stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Arm 4: run the iterative navigation loop (#287).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--config", default="benchmarks/fixture/config.yaml")
    parser.add_argument("--queries", default="benchmarks/fixture/golden.yaml")
    parser.add_argument("--corpus", default="benchmark-docs")
    parser.add_argument("--data-dir", default=None,
                        help="Override indexing.data_dir (a scratch dir is recommended)")
    parser.add_argument("--override", default=str(DEFAULT_OVERRIDE),
                        help="Deployment override to install under the data dir "
                             "(default: benchmarks/scope-runs/domains.override.yaml)")
    parser.add_argument("--no-override", action="store_true",
                        help="Do not install the override (scoped searches will be empty)")
    parser.add_argument("--reindex", action="store_true",
                        help="Force a full reindex before the run")
    parser.add_argument("--max-calls", type=int, default=DEFAULT_MAX_CALLS)
    parser.add_argument("--max-inspections", type=int, default=DEFAULT_MAX_INSPECTIONS)
    parser.add_argument("--budget-chars", type=int, default=8000)
    parser.add_argument("--top-k", type=int, default=DEFAULT_TOP_K)
    parser.add_argument("--margin-min", type=float, default=DEFAULT_MARGIN_MIN)
    parser.add_argument("--discovery-stop", action="store_true",
                        help="Stop after the discovery search when its rank-1 "
                             "is the expected document (oracle-assisted: uses "
                             "the golden set's expect list)")
    parser.add_argument("--indices", default=None,
                        help="Comma-separated 1-based query indices (default: all)")
    parser.add_argument("--out-jsonl", default=None)
    parser.add_argument("--out-json", default=None)
    parser.add_argument("--scrub", action="store_true",
                        help="Drop generated_at and tokenise absolute paths")
    args = parser.parse_args(argv)

    if args.max_calls < 1:
        raise SystemExit("error: --max-calls must be >= 1")
    if args.max_inspections < 0:
        raise SystemExit("error: --max-inspections must be >= 0")
    if args.budget_chars < 1:
        raise SystemExit("error: --budget-chars must be >= 1")
    if args.top_k < 1:
        raise SystemExit("error: --top-k must be >= 1")

    sys.path.insert(0, str(REPO_ROOT / "tools"))
    import eval_retrieval as er
    import select_scope

    queries = er.load_golden_set(args.queries)
    if not queries:
        raise SystemExit("error: golden set is empty")
    selected_indices = None
    if args.indices:
        selected_indices = set()
        for token in args.indices.split(","):
            token = token.strip()
            if not token:
                continue
            try:
                value = int(token)
            except ValueError:
                raise SystemExit(f"error: --indices value {token!r} is not an integer")
            if not 1 <= value <= len(queries):
                raise SystemExit(f"error: --indices value {value} is out of range")
            selected_indices.add(value)

    override = None if args.no_override else Path(args.override)
    if override is not None and not override.is_file():
        raise SystemExit(f"error: override not found: {override}")
    server, config, index_stats = build_server(
        args.config, args.data_dir, override, args.corpus, args.reindex
    )
    tools = MCPTools(server, args.corpus)

    rationale = load_rationale()
    doc_member = document_members(rationale)

    def selector(query: str) -> dict:
        return select_scope.select(query, rationale)

    trace: list[dict] = []
    records: list[dict] = []
    for index, row in enumerate(queries, start=1):
        if selected_indices is not None and index not in selected_indices:
            continue
        expect = list(row.get("expect") or [])
        steps, summary = run_query(
            tools=tools,
            query_idx=index,
            query=row["query"],
            expect=expect,
            doc_member=doc_member,
            selector=selector,
            corpus=args.corpus,
            max_calls=args.max_calls,
            max_inspections=args.max_inspections,
            budget_chars=args.budget_chars,
            top_k=args.top_k,
            margin_min=args.margin_min,
            discovery_stop=args.discovery_stop,
        )
        trace.extend(steps)
        records.append(summary)

    trace_text = "\n".join(
        json.dumps(step, sort_keys=True, ensure_ascii=False) for step in trace
    )
    if trace:
        trace_text += "\n"
    payload = {
        "schema": "guaipeca-arm4-run/1",
        "config": args.config,
        "queries_file": args.queries,
        "corpus": args.corpus,
        "model": config.embedding.model,
        "dimensions": config.embedding.dimensions,
        "index": {
            "files_indexed": index_stats.get("files_indexed"),
            "chunks_created": index_stats.get("chunks_created"),
            "generation": index_stats.get("generation"),
        },
        "loop": {
            "max_calls": args.max_calls,
            "max_inspections": args.max_inspections,
            "budget_chars": args.budget_chars,
            "top_k": args.top_k,
            "margin_min": args.margin_min,
            "no_progress": True,
            "terminal_widen": True,
            "discovery_stop": args.discovery_stop,
        },
        "provenance": {
            "golden_set_sha256": er._file_sha256(Path(args.queries)),
            "rationale_sha256": er._file_sha256(RATIONALE_PATH),
            "override_sha256": er._file_sha256(override) if override else None,
            "trace_sha256": sha256_text(trace_text),
        },
        "aggregate": aggregate(records, trace),
        "per_query": records,
    }
    if args.scrub:
        for record in payload["per_query"]:
            record["query"] = record["query"].replace(
                str(REPO_ROOT), "<repo>"
            )
    else:
        payload["generated_at"] = time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime()
        )

    if args.out_jsonl:
        path = Path(args.out_jsonl)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(trace_text, encoding="utf-8")
        print(f"Wrote trace: {path} ({len(trace)} lines)")
    if args.out_json:
        path = Path(args.out_json)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(payload, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        print(f"Wrote summary: {path}")

    agg = payload["aggregate"]
    print(
        f"n={agg['n']} hit@1={agg['hit@1']} ({agg['hits']}/{agg['n']}) "
        f"misses={agg['misses']} calls mean={agg['calls']['mean']} "
        f"inspections mean={agg['inspections']['mean']} "
        f"cum_chars mean={agg['cum_chars']['mean']} "
        f"delivered mean={agg['delivery_chars']['mean']}"
    )
    print(f"stop reasons: {agg['stop_reasons']}")
    print(f"attribution: {agg['attribution']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
