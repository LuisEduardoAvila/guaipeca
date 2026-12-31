#!/usr/bin/env python3
"""Retrieval quality harness for Guaipeca.

Measures recall@k, MRR@K, NDCG@K, hit@1 and recall@budget for a golden query
set against a live Guaipeca deployment, comparing search modes side by side
(dense-only vs BM25 vs hybrid vs hybrid+toc_rerank).

Why this exists
---------------
Guaipeca's `search.hybrid` defaults to `True` (BM25+FAISS fusion) and
`search.toc_rerank` defaults to `False`. This harness lets operators
measure whether the defaults match THEIR corpora: does hybrid actually
improve retrieval, or does toc_rerank help enough to warrant enabling it?

Design
------
- Imports the real `Searcher` from the installed package, so the harness
  measures actual production retrieval (chunking, corpus weights, RRF fusion,
  toc_rerank) rather than a reimplementation.
- A golden query is scored as a HIT if ANY expected source file appears in the
  top-k results. This avoids requiring exact chunk-ID stability across modes.
- MRR@K and NDCG@K use the rank of the first correct result (1-based), capped at
  the maximum cutoff K.
- Modes are measured over the SAME loaded index in one process, so the
  comparison is apples-to-apples (same embedding cache, same model).

Budget-aware recall
-------------------
``recall@budget`` charges results in rank order by the full chunk text
(``get_chunk(chunk_id)["text"]``), not by ``summary``. A scored query is a
budget hit only when the first result matching ``expect`` is fully delivered
within the budget AND every result charged up to and including that match has
retrievable text. A missing or empty chunk is a budget miss, not a 0-char
delivery, so absent evidence cannot inflate the aggregate. This models chunk
delivery only: documents mode is not modelled and ``budget.return_mode``
records that limit. BM25 results are charged through the same ``get_chunk``
lookup.

Golden set format (YAML or JSON)
--------------------------------
    queries:
      - query: "HFM consolidation journal entries"
        corpus: epm-docs          # optional: restrict search to one corpus
        expect:                   # any of these filenames/paths counts as a hit
          - hfm_admin_guide.pdf
          - consolidation_notes.md
        notes: "should hit the data-audit section"
        kind: semantic            # optional: lexical | semantic | distractor | ...

`expect` entries are matched by basename OR by substring of the result's
source_path / location, case-insensitive.

`must_not` (#290) is an OPTIONAL list of filenames naming the plausible-WRONG
target of a mixed-family row -- the other family's page that a reader could
land on. It has two jobs and both are kept:

- **assertion** -- a must_not target at rank 1 is a ROW-LEVEL FAILURE of the
  row's claim, listed in the mode report's `must_not_violations` and printed at
  the end of the run. It is reported SEPARATELY from `hit@1` and never folded
  into it: a row can be a hit (expect at rank 2) and still fail.
- **admission** -- the wrong arm's rank is recorded per row as
  `must_not_rank`, which is what the ambiguity split (`against` / `favoured`)
  is read from. `null` means the wrong arm did not appear in the top-k.

A must_not filename is NEVER scored: it is not an `expect`, and no metric
reads `must_not_rank`. A row with `must_not` and the same row without it
produce identical `hit@1`, `MRR` and recall. The exit code stays 0 -- this is a
measurement tool; a violation is reported, not thrown.

`kind` may be given explicitly, extracted from a ``kind:<value>`` token in
``notes``, or default to ``uncategorized``.

Usage
-----
    python tools/eval_retrieval.py --queries tools/golden_queries.yaml
    python tools/eval_retrieval.py --queries ... --cutoffs 5,10 --json out.json
    python tools/eval_retrieval.py --queries ... --modes dense,bm25,hybrid
    python tools/eval_retrieval.py --queries ... --budget-chars 500

    # Evaluate with a specific model (isolated index under data_dir/eval/...)
    python tools/eval_retrieval.py --queries ... --model all-MiniLM-L6-v2

    # Arm 3 (#287): scope each row by a recorded selector plan, and write a
    # payload that names no machine-local path (the record is committed)
    python tools/eval_retrieval.py --queries benchmarks/fixture/golden.yaml \
        --scope-plan benchmarks/scope-runs/arm3-selection-A.json \
        --scrub-paths --json benchmarks/scope-runs/arm3-A.json

    # Calibrate a relevance floor (issue #12). No defaults are derived in code;
    # this exists so the numbers quoted in a PR can be reproduced.
    python tools/eval_retrieval.py --calibrate --on-topic "HFM consolidation" \
        --off-topic "sourdough starter" --off-topic "nginx reverse proxy"

Exit code is 0 on success (this is a measurement tool, not a gate); use --fail-on
later if you want CI gating.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

try:  # `python tools/eval_retrieval.py` and `python -m tools.eval_retrieval`
    import eval_answerable as ea
    import evidence_identity as ei
except ImportError:  # pragma: no cover - package import path
    from tools import eval_answerable as ea
    from tools import evidence_identity as ei

# ---------------------------------------------------------------------------
# Golden set loading
# ---------------------------------------------------------------------------

SUPPORTED_SET_SUFFIXES = (".yaml", ".yml", ".json")

# The grain a query set reports evidence identity on. It is a property of the
# query file, not of a query row; `chunk` is the default so every existing
# headerless fixture keeps loading unchanged (#275).
EVIDENCE_GRAINS = ("chunk", "section", "file")
DEFAULT_EVIDENCE_GRAIN = "chunk"

# The row keys this harness consumes or knowingly carries (#269, T4). A key
# outside this set is refused rather than silently dropped: a dropped scope
# field would turn a scoped run into an unscoped one without saying so. The
# non-scope keys are already present in tracked fixtures and are carried
# unchanged; `domains` is the only scope key this harness understands.
# `must_not` (#290) is the plausible-wrong target for a mixed-family row: it is
# reported and checked, never scored, so it is not an `expect`.
QUERY_ROW_KEYS = frozenset({
    "query", "corpus", "corpora", "expect", "expected", "notes", "kind",
    "domains", "must_not",
    # Pre-existing fixture metadata, not consumed by the harness.
    "alternate", "anchor", "evidence", "caveat", "control", "dilution",
})

RECALL_BUDGET_KEY = "recall@budget"
BUDGET_UNIT = "chars"
BUDGET_RETURN_MODE = "chunks"
BUDGET_EVIDENCE = "chunk_text"
BUDGET_RULE = (
    "charge results in rank order by full chunk text length; a scored query "
    "is a budget hit iff the first result matching any expect is fully "
    "delivered (cumulative chars through that result <= value) and every "
    "charged result has retrievable text (a missing or empty chunk is a miss, "
    "not a 0-char delivery)"
)

# Answerable-rate wiring (part of #123). Paths are resolved from this file, not
# from the caller's cwd, so the report records exactly these prompt files.
_REPO_ROOT = Path(__file__).resolve().parent.parent
_ANSWERABLE_DIR = _REPO_ROOT / "benchmarks" / "answerable"
ANSWERER_PROMPT_PATH = _ANSWERABLE_DIR / "prompts" / "answerer.md"
JUDGE_PROMPT_PATH = _ANSWERABLE_DIR / "prompts" / "judge.md"
# The gold answers are an input even on a retrieval-only run, and --json must
# never overwrite them. Anchor the default to this checkout: a cwd-relative
# default would resolve to a different file when the tool is run from another
# directory, so the alias guard would miss an absolute --json pointing at the
# tracked answers.
DEFAULT_ANSWERS_PATH = str(_REPO_ROOT / "benchmarks" / "fixture" / "answers.yaml")
# Anchored like the gold answers: the artifact guard must not depend on cwd.
DEFAULT_ANSWERABLE_JSON = str(
    _REPO_ROOT / "benchmarks" / "answerable" / "report.json"
)
# Deep enough that the fixture's 8000-character budget binds rather than the
# retrieval cutoff. This is independent of --cutoffs on purpose (see #123).
DEFAULT_ANSWERABLE_TOP_K = 50


def _extract_kind(raw: dict) -> str:
    """Kind precedence: explicit field > notes regex > default.

    Delegates to :func:`eval_answerable.extract_kind` so the recording path and
    replay share one definition and cannot drift apart.
    """
    return ea.extract_kind(raw)


def load_golden_set(path: str) -> list[dict]:
    """Load a golden query set from YAML or JSON.

    Returns a list of normalised query dicts:
        {"query": str, "corpus": str|None, "expect": list[str],
         "must_not": list[str], "notes": str, "kind": str,
         "evidence_grain": str, "domains": list[str]|None}

    ``domains`` is the per-row scope (#269): ``None`` when the key is absent,
    otherwise a non-empty list of domain ids. An empty list is refused because
    it selects nothing, and a bare string is refused because iterating it would
    silently split an id into characters. An unknown row key is refused rather
    than dropped.

    A top-level ``evidence_grain`` (``chunk`` | ``section`` | ``file``) is
    validated once and carried onto every dict; absent or ``null`` means
    ``chunk``. A per-row ``evidence_grain`` is refused: the grain belongs to the
    file, and one list must not mix grains.
    """
    p = _canonical(path)
    if not p.is_file():
        raise SystemExit(f"error: golden set not found: {ea.display_path(p)}")

    text = p.read_text(encoding="utf-8")
    suffix = p.suffix.lower()

    if suffix == ".json":
        data = json.loads(text)
    elif suffix in (".yaml", ".yml"):
        try:
            import yaml  # type: ignore
        except ImportError:
            raise SystemExit(
                "error: PyYAML not installed; use a .json golden set or "
                "`pip install pyyaml`"
            )
        data = yaml.safe_load(text)
    else:
        raise SystemExit(
            f"error: unsupported golden set format {suffix!r}; "
            f"use one of {SUPPORTED_SET_SUFFIXES}"
        )

    if isinstance(data, dict):
        queries = data.get("queries") or []
        raw_grain = data.get("evidence_grain")
    elif isinstance(data, list):
        queries = data
        raw_grain = None
    else:
        raise SystemExit("error: golden set must be a list or {'queries': [...]}")

    # A present-but-non-string value (`7`, `[section]`) is refused rather than
    # coerced: a grain is a name, and a coerced one would be a guess.
    if raw_grain is None or raw_grain == "":
        grain = DEFAULT_EVIDENCE_GRAIN
    elif not isinstance(raw_grain, str) or raw_grain not in EVIDENCE_GRAINS:
        raise SystemExit(
            f"error: evidence_grain must be one of {EVIDENCE_GRAINS}, "
            f"got {raw_grain!r}"
        )
    else:
        grain = raw_grain

    normalised = []
    for i, raw in enumerate(queries):
        if isinstance(raw, str):
            raw = {"query": raw, "expect": []}
        if not isinstance(raw, dict) or not raw.get("query"):
            raise SystemExit(f"error: query #{i} missing 'query' field")
        if "evidence_grain" in raw:
            raise SystemExit(
                f"error: query #{i} sets evidence_grain per query; declare it "
                "once at the top level of the query file"
            )
        unknown = set(raw) - QUERY_ROW_KEYS
        if unknown:
            named = ", ".join(sorted(unknown))
            raise SystemExit(
                f"error: query #{i} has unknown key(s) {named}; allowed row "
                f"keys are {', '.join(sorted(QUERY_ROW_KEYS))}"
            )

        raw_domains = raw.get("domains")
        if raw_domains is None:
            domains = None
        elif isinstance(raw_domains, str):
            raise SystemExit(
                f"error: query #{i} 'domains' must be a list of domain ids, "
                f"not a string ({raw_domains!r}); use domains: [dom:...]"
            )
        elif not isinstance(raw_domains, list):
            raise SystemExit(
                f"error: query #{i} 'domains' must be a list of domain ids, "
                f"got {raw_domains!r}"
            )
        elif not raw_domains:
            raise SystemExit(
                f"error: query #{i} 'domains' is an empty list; an empty "
                "scope selects nothing. Omit the key for an unscoped row"
            )
        else:
            domains = []
            for value in raw_domains:
                if not isinstance(value, str) or not value.strip():
                    raise SystemExit(
                        f"error: query #{i} 'domains' entries must be "
                        f"non-empty strings, got {value!r}"
                    )
                domains.append(value.strip())
            if len(set(domains)) != len(domains):
                raise SystemExit(
                    f"error: query #{i} 'domains' lists a duplicate domain id"
                )

        expect = raw.get("expect") or raw.get("expected") or []
        if isinstance(expect, str):
            expect = [expect]

        # `must_not` (#290) is OPTIONAL and defaults to empty. It is parsed with
        # the same strictness as `domains` for the same reason: a malformed value
        # that loaded as "no must_not" would silently drop the row's ambiguity
        # check, i.e. a row that is supposed to fail would quietly pass.
        raw_must_not = raw.get("must_not")
        if raw_must_not is None:
            must_not = []
        elif isinstance(raw_must_not, str):
            raise SystemExit(
                f"error: query #{i} 'must_not' must be a list of filenames, "
                f"not a string ({raw_must_not!r}); use must_not: [file.md]"
            )
        elif not isinstance(raw_must_not, list):
            raise SystemExit(
                f"error: query #{i} 'must_not' must be a list of filenames, "
                f"got {raw_must_not!r}"
            )
        elif not raw_must_not:
            raise SystemExit(
                f"error: query #{i} 'must_not' is an empty list; omit the key "
                "for a row that has no plausible-wrong target"
            )
        else:
            must_not = []
            for value in raw_must_not:
                if not isinstance(value, str) or not value.strip():
                    raise SystemExit(
                        f"error: query #{i} 'must_not' entries must be "
                        f"non-empty strings, got {value!r}"
                    )
                must_not.append(value.strip())
            if len(set(must_not)) != len(must_not):
                raise SystemExit(
                    f"error: query #{i} 'must_not' lists a duplicate filename"
                )

        normalised.append(
            {
                "query": str(raw["query"]).strip(),
                "corpus": raw.get("corpus") or raw.get("corpora"),
                "expect": [str(e) for e in expect],
                "must_not": must_not,
                "notes": str(raw.get("notes", "")),
                "kind": _extract_kind(raw),
                "evidence_grain": grain,
                "domains": domains,
            }
        )
    _require_single_grain(normalised)
    return normalised


def _require_single_grain(queries: list[dict]) -> None:
    """Refuse a query list that declares more than one ``evidence_grain``.

    A single query file cannot produce two grains, so this is vacuous for
    ``load_golden_set``'s own output. It exists for the second boundary -- a
    caller that combines two loaded lists, and ``main`` must reach the refusal
    before it touches the index.
    """
    first = None
    for q in queries:
        grain = q.get("evidence_grain", DEFAULT_EVIDENCE_GRAIN)
        if first is None:
            first = (q, grain)
        elif grain != first[1]:
            raise SystemExit(
                "error: query sets declare different evidence_grain values "
                f"({first[0]['query']}: {first[1]!r}, "
                f"{q['query']}: {grain!r}); refusing to aggregate across grains"
            )


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------


def _result_keys(result: dict) -> list[str]:
    """All lowercased strings a golden 'expect' entry can match against."""
    keys = []
    for field in ("source_path", "location", "filename"):
        val = result.get(field)
        if val:
            keys.append(str(val).lower())
            keys.append(os.path.basename(str(val)).lower())
    return keys


def _matches(result: dict, expected: str) -> bool:
    needle = expected.lower().strip()
    if not needle:
        return False
    return any(needle in key for key in _result_keys(result))


def first_hit_rank(results: list[dict], expect: list[str]) -> int | None:
    """1-based rank of the first result matching any expected source, else None."""
    if not expect:
        return None
    for rank, r in enumerate(results, start=1):
        if any(_matches(r, e) for e in expect):
            return rank
    return None


def must_not_rank(results: list[dict], must_not: list[str]) -> int | None:
    """1-based rank of the first result matching any ``must_not`` source, else None.

    ``must_not`` (#290) names the plausible-WRONG page of a mixed-family row: the
    other family's page a reader could land on if the retriever ranked by the
    shared concept alone. It is a MEASUREMENT, not a target: this helper only
    reads the ranking, and no metric consumes its return value, so a must_not
    filename can never count as a hit.
    """
    if not must_not:
        return None
    return first_hit_rank(results, must_not)


def compute_metrics(
    ranks: list[int | None],
    cutoffs: list[int],
    budget_hits: list[bool] | None = None,
) -> dict:
    """Aggregate metrics over a list of first-hit ranks.

    ``ndcg@K`` is document-level binary with one relevant target per query
    (IDCG = 1).  Under this schema it is a monotone transform of first-hit
    rank and adds no signal beyond MRR@K, but it is the honest version of
    what the issue asks for.  Graded / per-chunk NDCG needs judgements that
    do not exist in the repo.

    ``budget_hits`` is the aligned per-query budget verdict. When given, the
    result gains ``recall@budget``; when ``None`` the key is absent, so callers
    that do not model a budget cannot silently report ``0.0``.
    """
    K = max(cutoffs) if cutoffs else 0
    n = len(ranks)
    if budget_hits is not None and len(budget_hits) != n:
        raise ValueError(
            f"len(budget_hits)={len(budget_hits)} does not match len(ranks)={n}; "
            "the budget verdicts would be misaligned"
        )
    if budget_hits is not None:
        for i, (rank, hit) in enumerate(zip(ranks, budget_hits)):
            if hit and (rank is None or rank > K):
                raise ValueError(
                    f"budget_hits[{i}]=True with rank={rank!r}; a budget hit "
                    f"must have a rank within the max cutoff {K} so "
                    f"recall@budget can never exceed recall@{K}"
                )
    zeros = {f"recall@{c}": 0.0 for c in cutoffs}
    if budget_hits is not None:
        zeros[RECALL_BUDGET_KEY] = 0.0
    zeros.update({f"mrr@{K}": 0.0, f"ndcg@{K}": 0.0, "hit@1": 0.0, "n_scored": n})
    if n == 0:
        return zeros

    def _dcg(rank: int | None, k: int) -> float:
        if rank is None or rank > k:
            return 0.0
        return 1.0 / math.log2(rank + 1)

    out = {"n_scored": n}
    for c in cutoffs:
        hits = sum(1 for r in ranks if r is not None and r <= c)
        out[f"recall@{c}"] = hits / n
    if budget_hits is not None:
        out[RECALL_BUDGET_KEY] = sum(1 for h in budget_hits if h) / n

    mrr_hits = [r for r in ranks if r is not None and r <= K]
    out[f"mrr@{K}"] = (sum(1.0 / r for r in mrr_hits) / n) if n else 0.0
    out[f"ndcg@{K}"] = (sum(_dcg(r, K) for r in ranks) / n) if n else 0.0
    out["hit@1"] = sum(1 for r in ranks if r == 1) / n
    return out


def result_char_sizes(
    searcher, results: list[dict]
) -> tuple[list[int], list[str], list[bool]]:
    """Delivered size of each result: len(get_chunk(chunk_id)['text']).

    Returns (sizes, missing, has_text). A result with no chunk_id, an unknown
    chunk_id, a ``get_chunk`` failure or empty text gets size 0, its id is
    recorded in ``missing`` and ``has_text`` is False for its position. A
    single lookup failure must not abort the whole evaluation: the documented
    miss semantics already say absent evidence is a budget miss, so a raising
    searcher is treated exactly like an absent chunk. ``has_text`` is aligned
    with ``results`` so the budget walk can refuse to score a query whose
    charged evidence never arrived, instead of charging the absent chunk 0 and
    calling that a delivery.
    """
    sizes: list[int] = []
    missing: list[str] = []
    has_text: list[bool] = []
    for result in results:
        chunk_id = result.get("chunk_id")
        text = None
        if chunk_id:
            try:
                chunk = searcher.get_chunk(chunk_id)
            except Exception:
                chunk = None
            if chunk is not None:
                text = chunk.get("text")
        if text:
            sizes.append(len(text))
            has_text.append(True)
        else:
            sizes.append(0)
            missing.append(str(chunk_id) if chunk_id else "<no chunk_id>")
            has_text.append(False)
    return sizes, missing, has_text


def _validate_budget(budget: int) -> None:
    """Refuse a budget that cannot be a positive character count.

    ``bool`` is an ``int`` subclass, so it must be rejected explicitly:
    ``True`` would silently act as a 1-char budget.
    """
    if isinstance(budget, bool) or not isinstance(budget, int):
        raise ValueError(f"budget must be an int >= 1, got {budget!r}")
    if budget < 1:
        raise ValueError(f"budget must be >= 1, got {budget}")


def budget_walk(
    results: list[dict],
    expect: list[str],
    sizes: list[int],
    budget: int,
    *,
    has_text: list[bool],
) -> tuple[int | None, int, bool]:
    """(chars_to_expected, delivered_chars, budget_hit).

    Reuses first_hit_rank, so the rank metric and the budget verdict cannot
    disagree. Raises ValueError if the budget is not a positive int, if the
    sizes or the evidence mask do not align with the results, or if the mask
    claims text for a zero-sized chunk.

    ``has_text`` is the aligned evidence mask from ``result_char_sizes`` and is
    required: a charged result (every result through the match, inclusive)
    without retrievable text makes the query a budget miss. A missing chunk is
    charged 0 chars, so without this check a zero-delivery query would read as
    a full recall@budget hit and a missing earlier chunk would understate the
    cumulative charge and turn a real miss into a hit.
    """
    _validate_budget(budget)
    if len(sizes) != len(results):
        raise ValueError(
            f"len(sizes)={len(sizes)} does not match len(results)={len(results)}; "
            "sizes would charge the wrong chunk"
        )
    if len(has_text) != len(results):
        raise ValueError(
            f"len(has_text)={len(has_text)} does not match "
            f"len(results)={len(results)}; the evidence mask would mark the "
            "wrong chunk missing"
        )
    for i, (flag, size) in enumerate(zip(has_text, sizes)):
        if flag and size <= 0:
            raise ValueError(
                f"has_text[{i}] is True but sizes[{i}]={size}; a chunk flagged "
                "as having text must charge a positive size"
            )
    rank = first_hit_rank(results, expect)
    delivered = sum(sizes)
    if rank is None:
        return None, delivered, False
    chars_to_expected = sum(sizes[:rank])
    hit = bool(all(has_text[:rank]) and chars_to_expected <= budget)
    return chars_to_expected, delivered, hit


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------


def evaluate_mode(
    searcher,
    queries: list[dict],
    mode: str,
    toc_rerank: bool = False,
    cutoffs: tuple[int, ...] = (5, 10),
    *,
    budget: int,
    record_results: bool = False,
    flag_domains: list[str] | None = None,
    scope_plan: dict | None = None,
) -> dict:
    """Run all queries in one mode; return aggregate metrics + per-query detail.

    ``mode`` is one of ``dense``, ``bm25``, ``hybrid``.
    ``toc_rerank`` is toggled by mutating the config object the Searcher already
    holds (the Searcher reads ``config.search.toc_rerank`` at query time), so no
    re-instantiation is needed.

    ``budget`` is the character budget used for ``recall@budget``. It is
    keyword-only and required so a caller cannot silently record at a default
    that ignores config or a flag. It must be a positive int, checked here at
    the public boundary before any config mutation or search work.

    ``record_results`` turns the per-result evidence record on (``--record-results``).
    It is off by default, and when off no ``results`` key is created at all.

    ``flag_domains`` is the ``--domains`` value (#269, T5). ``None`` means the
    flag was not given, so each row's own ``domains`` field decides; a list
    wins over the row field. The resolved list is passed only to
    ``searcher.search``; bm25 is refused in both layers (see
    ``_evaluate_mode_inner``).

    ``scope_plan`` is ``load_scope_plan``'s result (#287 arm 3). When present
    it beats the row field (an explicit ``--domains`` still beats it) and a
    row it puts on ``None`` runs unscoped, recorded with ``scope.source:
    "plan"``.
    """
    _validate_budget(budget)
    _require_single_grain(queries)
    max_k = max(cutoffs) if cutoffs else 0
    original_toc = searcher.config.search.toc_rerank
    searcher.config.search.toc_rerank = toc_rerank
    try:
        return _evaluate_mode_inner(
            searcher,
            queries,
            mode,
            toc_rerank,
            max_k,
            cutoffs,
            budget=budget,
            record_results=record_results,
            flag_domains=flag_domains,
            scope_plan=scope_plan,
        )
    finally:
        searcher.config.search.toc_rerank = original_toc


def _evaluate_mode_inner(
    searcher,
    queries: list[dict],
    mode: str,
    toc_rerank: bool,
    max_k: int,
    cutoffs: tuple[int, ...],
    *,
    budget: int,
    record_results: bool = False,
    flag_domains: list[str] | None = None,
    scope_plan: dict | None = None,
) -> dict:
    # The second boundary for the bm25 refusal (#269, T5, §3.3): `main` refuses
    # before the index loop, and this one catches a caller that bypasses it
    # (a test, a notebook, a wrapper) so a post-filtered bm25 result cannot be
    # produced by accident. The precedent is `_require_single_grain`.
    row_scope_requested = any(q.get("domains") for q in queries)
    if scope_plan is not None:
        # A plan-selected scope is a scope: bm25 takes none (#287).
        row_scope_requested = True
    if mode == "bm25" and (flag_domains is not None or row_scope_requested):
        raise SystemExit(
            "error: --domains cannot scope the bm25 mode: Searcher.search_bm25 "
            "takes no scope parameters, and filtering its results after the "
            "cutoff is not the scoped-search operation (narrowing happens "
            "before ranking). Drop bm25: --modes hybrid   or   --modes "
            "dense,hybrid"
        )
    ranks: list[int | None] = []
    budget_hits: list[bool] = []
    must_not_rows: list[tuple[dict, int | None, int | None]] = []
    missing_total = 0
    missing_ids: list[str] = []
    per_query = []
    # The record's corpus name: the config's first corpus, which is what the
    # fixture run reports on. A result that carries its own ``corpus`` wins over
    # this fallback (see evidence_identity.row).
    # shortcut: with no corpora this fallback is "", and a result that also
    # carries no ``corpus`` composes ":<hex>" -- an id with no corpus in front of
    # it. Unreachable from index.py, which sets ``corpus`` on every result;
    # upgrade to "missing" (or a refusal) if a result source that omits it is added.
    corpus_name = next(iter(getattr(searcher, "corpora", None) or {}), "")
    # Declared once per list; _require_single_grain already refused a mixture.
    grain = queries[0].get("evidence_grain", DEFAULT_EVIDENCE_GRAIN) if queries else DEFAULT_EVIDENCE_GRAIN

    for q_index, q in enumerate(queries, start=1):
        corpora = _row_corpora(q)

        if mode == "bm25":
            # search_bm25 always returns chunk results; it has no return_mode.
            res = searcher.search_bm25(q["query"], top_k=max_k, corpora=corpora)
            scope = None
            scope_source = "none"
            plan_record = None
        else:
            row_domains = q.get("domains")
            plan_record = None
            if scope_plan is not None:
                # Precedence mirrors --domains over the row field: an explicit
                # flag wins, then the plan, then the row's own domains: (#287).
                # A plan row that abstained is unscoped — the unscoped arm's
                # behaviour on that row, recorded as such and not as an error.
                member = scope_plan["members"].get(q_index)
                scope = [member] if member is not None else None
                scope_source = "plan"
                plan_record = {
                    "plan_sha256": scope_plan["sha256"],
                    "weighting": scope_plan["weighting"],
                    "member": member,
                    "abstain": member is None,
                }
            elif flag_domains is not None:
                scope = flag_domains
                scope_source = "flag"
            elif row_domains:
                scope = row_domains
                scope_source = "row"
            else:
                scope = None
                scope_source = "none"
            # The flag wins over the row field (#269, T5): that is how the
            # wrong-domain control forces every query into one member while
            # the oracle arm runs from the row fields.
            # The scope keyword is passed only when one was resolved: an
            # unscoped call keeps the existing argument list, argument for
            # argument, so every existing caller and test double keeps its
            # shape (and the flag-off payload stays byte-identical).
            narrowing = {"domains": scope} if scope is not None else {}
            res = searcher.search(
                q["query"],
                top_k=max_k,
                corpora=corpora,
                hybrid=(mode == "hybrid"),
                return_mode=BUDGET_RETURN_MODE,
                **narrowing,
            )
        results = res.get("results", [])
        rank = first_hit_rank(results, q["expect"])
        # Admission (#290): the wrong arm's rank is RECORDED for the ambiguity
        # split, next to -- not instead of -- the assertion below. Both are
        # computed from `results` only; neither feeds `ranks`, so hit@1, MRR and
        # every cutoff are identical with and without a must_not.
        wrong_rank = must_not_rank(results, q.get("must_not") or [])
        if q.get("must_not"):
            must_not_rows.append((q, rank, wrong_rank))
        sizes, _, has_text = result_char_sizes(searcher, results)
        chars_to_expected, delivered_chars, budget_hit = budget_walk(
            results, q["expect"], sizes, budget, has_text=has_text
        )
        # Only the charged prefix can make a query a budget miss, so only a
        # missing chunk inside it is missing evidence. Uncharged results (after
        # the match, or every result when there is no match) must not inflate
        # the count: they never contributed to a verdict.
        charged_missing: list[str] = []
        if rank is not None:
            for i in range(rank):
                if not has_text[i]:
                    chunk_id = results[i].get("chunk_id")
                    charged_missing.append(
                        str(chunk_id) if chunk_id else "<no chunk_id>"
                    )
        missing_total += len(charged_missing)
        missing_ids.extend(charged_missing)

        ranks.append(rank)
        budget_hits.append(budget_hit)
        per_query.append(
            {
                "query": q["query"],
                "expect": q["expect"],
                "notes": q["notes"],
                "kind": q["kind"],
                "rank": rank,
                "chars_to_expected": chars_to_expected,
                "delivered_chars": delivered_chars,
                "budget_hit": budget_hit,
                "top_files": [
                    os.path.basename(str(r.get("source_path", ""))) for r in results[:5]
                ],
                # Present only on a row that carries `must_not`, so every
                # existing row's payload stays byte-identical (#290).
                **(
                    {
                        "must_not": list(q["must_not"]),
                        "must_not_rank": wrong_rank,
                    }
                    if q.get("must_not")
                    else {}
                ),
                "error": res.get("error"),
                **(
                    {
                        "scope": {
                            "source": scope_source,
                            "domains": list(scope or []),
                            **(
                                {"plan": plan_record}
                                if plan_record is not None
                                else {}
                            ),
                        }
                    }
                    if (scope is not None or plan_record is not None)
                    else {}
                ),
                **(
                    {
                        "results": [
                            ei.row(r, grain=grain, corpus=corpus_name, rank=i)
                            for i, r in enumerate(results, start=1)
                        ]
                    }
                    if record_results
                    else {}
                ),
            }
        )

    # A benchmark that cannot search is not a benchmark. Surface search errors
    # instead of recording them as legitimate misses.
    errors = [pq["error"] for pq in per_query if pq.get("error")]
    if errors:
        raise SystemExit(
            f"error: {mode} mode failed on {len(errors)} of {len(queries)} "
            f"queries; first error: {errors[0]}"
        )

    # Aggregate over scored queries only (expect non-empty)
    scored_mask = [i for i, q in enumerate(queries) if q["expect"]]
    scored_ranks = [ranks[i] for i in scored_mask]
    scored_budget_hits = [budget_hits[i] for i in scored_mask]
    overall = compute_metrics(
        scored_ranks, list(cutoffs), scored_budget_hits
    )

    # Per-kind metrics
    by_kind: dict[str, list[int | None]] = {}
    by_kind_hits: dict[str, list[bool]] = {}
    for i in scored_mask:
        kind = queries[i]["kind"]
        by_kind.setdefault(kind, []).append(ranks[i])
        by_kind_hits.setdefault(kind, []).append(budget_hits[i])

    by_kind_metrics = {}
    for kind, kind_ranks in by_kind.items():
        by_kind_metrics[kind] = compute_metrics(
            kind_ranks, list(cutoffs), by_kind_hits[kind]
        )

    # Macro: every kind counts once, regardless of how many queries it has.
    # This is deliberately NOT a mean over queries (that is the pooled row).
    n_kinds = len(by_kind_metrics)
    macro = {
        key: (
            sum(m[key] for m in by_kind_metrics.values()) / n_kinds
            if n_kinds else 0.0
        )
        for key in overall
        if key != "n_scored"
    }
    macro["n_kinds"] = n_kinds

    if missing_ids:
        preview = ", ".join(missing_ids[:5])
        more = (
            f" (+{len(missing_ids) - 5} more)" if len(missing_ids) > 5 else ""
        )
        print(
            f"warning: {len(missing_ids)} charged result chunk(s) missing or "
            f"with empty text; any query whose charged prefix includes one is a "
            f"budget miss; first ids: {preview}{more}",
            file=sys.stderr,
        )

    return {
        "mode": mode,
        "toc_rerank": toc_rerank,
        "max_k": max_k,
        "cutoffs": list(cutoffs),
        "metrics": overall,
        "macro": macro,
        "by_kind": by_kind_metrics,
        "budget_missing_chunks": missing_total,
        # Assertion (#290): a must_not target that takes rank 1 is a ROW-LEVEL
        # FAILURE of that row's claim -- the wrong family's page won -- and it is
        # reported HERE, in its own key, never folded into hit@1 (a row can be a
        # hit and still fail this: expect at rank 2, wrong arm at rank 1).
        # Absent when no row in the set carries must_not, so every existing
        # payload keeps its shape and the flag-off comparison is unaffected.
        **(
            {
                "must_not_violations": [
                    {
                        "query": q["query"],
                        "must_not": list(q["must_not"]),
                        "must_not_rank": wrong_rank,
                        "rank": rank,
                    }
                    for q, rank, wrong_rank in must_not_rows
                    if wrong_rank == 1
                ]
            }
            if must_not_rows
            else {}
        ),
        **(
            {"scoped_rows": sum(1 for pq in per_query if "scope" in pq)}
            if any("scope" in pq for pq in per_query)
            else {}
        ),
        "per_query": per_query,
    }


def _row_corpora(query: dict) -> list[str] | None:
    """The corpora one row's search is restricted to, or None for all (#297).

    Scoring (``evaluate_mode``), G3's partition count and G4's gate all
    resolve a row's corpora through this one helper. ``None`` is load-bearing:
    it is the ``corpora=`` argument that searches the whole deployment, so a
    caller asking "which corpora does this row score" must expand it to every
    corpus name, never read it as "none" (#297 F1).
    """
    corpus = query.get("corpus")
    if not corpus:
        return None
    if isinstance(corpus, str):
        return [c.strip() for c in corpus.split(",")]
    return list(corpus)


def _answerable_search(searcher, query: dict, mode: str, top_k: int) -> dict:
    """The same search dispatch ``evaluate_mode`` uses, with its own depth.

    The depth is deliberately not ``max(cutoffs)``: the answerable pass must
    offer enough results for the character budget to bind, otherwise the
    delivered set is a top-k slice and changing ``--cutoffs`` silently changes
    the pipeline metric.
    """
    corpora = _row_corpora(query)
    if mode == "bm25":
        return searcher.search_bm25(query["query"], top_k=top_k, corpora=corpora)
    return searcher.search(
        query["query"],
        top_k=top_k,
        corpora=corpora,
        hybrid=(mode == "hybrid"),
        return_mode=BUDGET_RETURN_MODE,
    )


def answerable_mode(
    searcher,
    queries: list[dict],
    *,
    mode: str,
    toc_rerank: bool,
    answerable_top_k: int,
    budget: int,
    answers: dict[str, dict],
    answerer_cmd: str | None,
    answerer_id: str,
    answerer_prompt: str,
    judge_cmd: str | None,
    judge_id: str,
    judge_prompt: str,
    cache_dir: str,
    readonly: bool,
    cmd_timeout: float,
    label: str | None = None,
) -> list[dict]:
    """Run the answerable pass for one full mode label.

    Searches with the same dispatch as ``evaluate_mode`` (same corpora filter,
    same ``toc_rerank``) but at ``answerable_top_k`` results, so the walk is
    bounded by the character budget rather than by the retrieval cutoff.
    ``deliver_context`` takes the rank-order prefix, then the answerer and
    judge run through the cached stage runner. Returns the per-query records
    the ``answerable/1`` payload expects.
    """
    ea._validate_budget(budget)
    if not isinstance(answerable_top_k, int) or answerable_top_k < 1:
        raise SystemExit(
            "error: --answerable-top-k must be a positive integer, "
            f"got {answerable_top_k!r}"
        )
    mode_label = label or mode
    original_toc = searcher.config.search.toc_rerank
    searcher.config.search.toc_rerank = toc_rerank
    records: list[dict] = []
    try:
        for query in queries:
            result = _answerable_search(
                searcher, query, mode, answerable_top_k
            )
            error = result.get("error")
            if error:
                raise SystemExit(
                    f"error: {mode_label} answerable pass failed on query "
                    f"{query['query']!r}: {error}"
                )
            delivery = ea.deliver_context(
                searcher, result.get("results", []), budget
            )
            entry = answers[query["query"]]
            gold = {
                "answer": entry["answer"],
                "key_points": list(entry["key_points"]),
            }

            answer_request = ea.build_answer_request(
                answerer_prompt, query["query"], delivery["context"]
            )
            answer_response, answer_key, _answer_delivery = (
                ea.run_stage_cached(
                    ea.STAGE_ANSWER,
                    answer_request,
                    stage_id=answerer_id,
                    prompt=answerer_prompt,
                    cache_dir=cache_dir,
                    command=answerer_cmd,
                    readonly=readonly,
                    timeout=cmd_timeout,
                    query=query["query"],
                    mode=mode_label,
                )
            )

            judge_request = ea.build_judge_request(
                judge_prompt,
                query["query"],
                gold,
                answer_response["answer"],
                delivery["context"],
            )
            verdict, judge_key, stored_delivery = ea.run_stage_cached(
                ea.STAGE_JUDGE,
                judge_request,
                stage_id=judge_id,
                prompt=judge_prompt,
                cache_dir=cache_dir,
                command=judge_cmd,
                readonly=readonly,
                timeout=cmd_timeout,
                query=query["query"],
                mode=mode_label,
                # Stored with the verdict so a replay recomputes the delivery
                # record (context hash, chars, chunk ids, stop) instead of
                # trusting the report.
                delivery=delivery,
            )
            # A cache hit returns the delivery block stored with the verdict:
            # same delivered context, but possibly a different stop/chunk id
            # list from this walk (for example after changing
            # --answerable-top-k). Record the cached one so the report and its
            # replay agree; the request hashes above already pin the context.
            if stored_delivery is not None:
                delivery = stored_delivery

            records.append(
                {
                    "query": query["query"],
                    "mode": mode_label,
                    "kind": query["kind"],
                    "gold_sha256": ea.gold_sha256(gold),
                    "context_sha256": ea.context_sha256(delivery["context"]),
                    "chunk_ids": list(delivery["chunk_ids"]),
                    "delivered_chars": delivery["delivered_chars"],
                    "stop": dict(delivery["stop"]),
                    "missing_chunk": delivery["missing_chunk"],
                    "answer": answer_response["answer"],
                    "answerable": verdict["answerable"],
                    "covered": list(verdict["covered"]),
                    "contradictions": list(verdict["contradictions"]),
                    "context_sufficient": verdict["context_sufficient"],
                    "reason": verdict["reason"],
                    "answer_key": answer_key,
                    "judge_key": judge_key,
                    "answer_request_sha256": ea.request_sha256(answer_request),
                    "judge_request_sha256": ea.request_sha256(judge_request),
                }
            )
    finally:
        searcher.config.search.toc_rerank = original_toc
    return records


def print_report(
    reports: list[dict],
    scored_total: int,
    model_name: str,
    dimensions: int,
    config_path: str,
    *,
    budget: int,
    answerable: dict[str, dict] | None = None,
) -> None:
    def _require_budget_metric(rep: dict, metrics: dict) -> None:
        if RECALL_BUDGET_KEY not in metrics:
            raise SystemExit(
                f"error: eval report '{rep['mode']}' is missing metric "
                f"'{RECALL_BUDGET_KEY}' (schema_version 1.3)"
            )

    # Fail once, up front: a pre-1.3 report would otherwise KeyError deep in
    # _row for the first table it happens to reach.
    for rep in reports:
        _require_budget_metric(rep, rep["metrics"])
        if "macro" in rep:
            _require_budget_metric(rep, rep["macro"])
        for kind_metrics in rep.get("by_kind", {}).values():
            _require_budget_metric(rep, kind_metrics)

    print()
    print("=" * 70)
    print(f"Guaipeca retrieval eval  (scored queries: {scored_total})")
    print(f"  model: {model_name}  ({dimensions}d)")
    print(f"  config: {config_path}")
    print(
        f"  budget: {budget} {BUDGET_UNIT}  "
        f"(evidence: full chunk text; return_mode: {BUDGET_RETURN_MODE})"
    )
    print("=" * 70)

    cols = reports[0]["cutoffs"] if reports else [5, 10]
    max_k = max(cols) if cols else 0
    labels = (
        [f"R@{c}" for c in cols]
        + [f"MRR@{max_k}", f"NDCG@{max_k}", "hit@1", f"B@{budget}"]
    )
    if answerable is not None:
        labels.append("Ans")
    labels.append("n")
    label_width = 18
    metric_width = 9
    n_width = 4

    def _ans_value(mode: str, *path) -> float | None:
        """Look up an ``answerable_rate`` without touching the no-flag path."""
        if answerable is None:
            return None
        node = answerable.get(mode)
        for key in path:
            if not isinstance(node, dict):
                return None
            node = node.get(key)
        if isinstance(node, bool) or not isinstance(node, (int, float)):
            return None
        return float(node)

    def _row(
        name: str,
        metrics: dict,
        count_key: str = "n_scored",
        ans: float | None = None,
    ) -> str:
        cells = [f"{name:<{label_width}}"]
        for c in cols:
            cells.append(f"{metrics[f'recall@{c}']:>{metric_width}.3f}")
        cells.extend([
            f"{metrics[f'mrr@{max_k}']:>{metric_width}.3f}",
            f"{metrics[f'ndcg@{max_k}']:>{metric_width}.3f}",
            f"{metrics['hit@1']:>{metric_width}.3f}",
            f"{metrics[RECALL_BUDGET_KEY]:>{metric_width}.3f}",
        ])
        if answerable is not None:
            cells.append(
                f"{'-':>{metric_width}}"
                if ans is None
                else f"{ans:>{metric_width}.3f}"
            )
        cells.append(f"{metrics[count_key]:>{n_width}}")
        return " ".join(cells)

    def _header(first_label: str, count_label: str) -> str:
        return " ".join(
            [f"{first_label:<{label_width}}"]
            + [f"{lbl:>{metric_width}}" for lbl in labels[:-1]]
            + [f"{count_label:>{n_width}}"]
        )

    header = _header("mode", "n")
    print(header)
    print("-" * len(header))
    for rep in reports:
        print(
            _row(
                rep["mode"],
                rep["metrics"],
                ans=_ans_value(rep["mode"], "answerable_rate"),
            )
        )
    print("-" * len(header))

    # Macro table (separate from the pooled one: pooled ``n`` is a query count,
    # macro ``k`` is a kind count).
    if any("macro" in rep for rep in reports):
        print()
        print("Macro average (each kind counts once; k = number of kinds)")
        macro_header = _header("macro", "k")
        print(macro_header)
        print("-" * len(macro_header))
        for rep in reports:
            if "macro" not in rep:
                continue
            print(
                _row(
                    f"macro/{rep['mode']}",
                    rep["macro"],
                    count_key="n_kinds",
                    ans=_ans_value(rep["mode"], "macro", "answerable_rate"),
                )
            )
        print("-" * len(macro_header))

    # By-kind table
    kinds = sorted({k for rep in reports for k in rep["by_kind"]})
    if kinds:
        print()
        print("By kind")
        by_kind_header = _header("mode/kind", "n")
        print(by_kind_header)
        print("-" * len(by_kind_header))
        for rep in reports:
            for kind in kinds:
                if kind not in rep["by_kind"]:
                    continue
                print(
                    _row(
                        f"{rep['mode']}/{kind}",
                        rep["by_kind"][kind],
                        ans=_ans_value(
                            rep["mode"], "by_kind", kind, "answerable_rate"
                        ),
                    )
                )
        print("-" * len(by_kind_header))


def print_per_query(reports: list[dict]) -> None:
    print()
    print(
        "Per-query first-hit rank  "
        "('.' = miss, '!' = found but past the budget)"
    )
    print("-" * 64)
    queries = reports[0]["per_query"] if reports else []
    for i, q in enumerate(queries):
        rank_cells = []
        for rep in reports:
            pq = rep["per_query"][i]
            if "budget_hit" not in pq:
                raise SystemExit(
                    f"error: eval per-query record '{q['query']}' is missing "
                    f"'budget_hit' (schema_version 1.3)"
                )
            r = pq["rank"]
            if r is None:
                rank_cells.append(".")
            else:
                rank_cells.append(f"{r}!" if not pq["budget_hit"] else f"{r}")
        print(f"  [{' '.join(f'{c:>3}' for c in rank_cells)}]  {q['query'][:52]}")
    print()
    print("  column order: " + " | ".join(rep["mode"] for rep in reports))


def print_must_not_violations(reports: list[dict]) -> None:
    """Report every must_not row whose wrong arm took rank 1 (#290).

    Printed unconditionally (not under ``--verbose``) because a violation is the
    row's claim failing, and a run that hides it is the failure the field exists
    to prevent. Silent when no row in the set carries ``must_not``, so an
    ordinary run prints exactly what it printed before.
    """
    rows = [
        (rep["mode"], v) for rep in reports for v in rep.get("must_not_violations", [])
    ]
    if not rows:
        return
    print()
    print("must_not violations (the wrong arm took rank 1; hit@1 is unaffected)")
    print("-" * 64)
    for mode, v in rows:
        expect_rank = "." if v["rank"] is None else str(v["rank"])
        print(
            f"  FAIL {mode:<7} expect@{expect_rank:<3} "
            f"must_not={','.join(v['must_not'])}  {v['query'][:44]}"
        )
    print()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def _write_json(path: str, payload) -> None:
    """Write JSON atomically, creating the parent directory.

    A crash mid-write must not leave a truncated artifact: the bytes go to a
    temporary file in the target directory, are fsynced, and only then replace
    the target. Any filesystem error is a named abort, not a traceback.
    """
    target = _canonical(path)
    body = json.dumps(payload, indent=2)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(target.parent), prefix=f".{target.name}.", suffix=".tmp"
        )
    except OSError as exc:
        raise SystemExit(f"error: could not write {target}: {exc}")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except OSError as exc:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise SystemExit(f"error: could not write {target}: {exc}")
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


_TRACKED_CACHE: set[Path] | None = None
_TRACKED_FAILED: bool = False


def _canonical(path: str | os.PathLike[str]) -> Path:
    """One canonical form for every CLI path: ``~`` expanded, then resolved.

    The guard, the writers and the readers must agree exactly, or a path can
    pass the check and be written somewhere else (a literal ``~`` is the
    cheapest way to arrange that). The definition lives in ``eval_answerable``
    because the report sanitiser needs the same form; this module imports it,
    so there is exactly one implementation.
    """
    return ea.canonical_path(path)


def _tracked_paths() -> set[Path] | None:
    """Every file git tracks in this checkout, resolved, cached per process.

    Returns ``None`` when git cannot be queried (no ``.git``, git not
    installed, dubious ownership, ...). ``None`` is not an empty set: the
    caller must fail closed rather than silently lose the structural rule.
    The output guard uses this rather than comparing against the inputs the
    run was given: an overridden input flag must not turn a checked-in
    artifact into a legal output.
    """
    global _TRACKED_CACHE, _TRACKED_FAILED
    if _TRACKED_FAILED:
        return None
    if _TRACKED_CACHE is None:
        try:
            # GIT_DIR/GIT_INDEX_FILE/GIT_WORK_TREE would make `git -C` list
            # another repository, and the guard would then fail open for every
            # tracked file outside the static list.
            env = {
                key: val
                for key, val in os.environ.items()
                if not key.startswith("GIT_")
            }
            completed = subprocess.run(
                ["git", "-C", str(_REPO_ROOT), "ls-files", "-z"],
                capture_output=True,
                check=True,
                env=env,
            )
            names = completed.stdout.decode("utf-8", "replace").split("\0")
            _TRACKED_CACHE = {
                (_REPO_ROOT / name).resolve() for name in names if name
            }
        except (OSError, subprocess.CalledProcessError):
            _TRACKED_FAILED = True
            return None
    return _TRACKED_CACHE


def _statically_protected_paths() -> dict[Path, str]:
    """Reviewed artifacts that stay protected even when git cannot be queried.

    The tracked-file rule depends on git. A source tarball, a container
    without git, or a checkout git refuses to read would otherwise turn it
    into a no-op, and ``--json`` could overwrite the published report or the
    gold data without ``--force``. These paths are the artifacts whose loss
    matters most, so they are refused from a static list that needs nothing
    from git (finding J1).
    """
    candidates = {
        _REPO_ROOT / "benchmarks" / "answerable" / "report.json": (
            "the checked-in answerable report"
        ),
        _REPO_ROOT / "benchmarks" / "fixture" / "answers.yaml": (
            "the reviewed gold answers"
        ),
        _REPO_ROOT / "benchmarks" / "fixture" / "golden.yaml": (
            "the reviewed golden query set"
        ),
        _REPO_ROOT / "benchmarks" / "fixture" / "config.yaml": (
            "the reviewed eval config"
        ),
        ANSWERER_PROMPT_PATH: "the answerer prompt",
        JUDGE_PROMPT_PATH: "the judge prompt",
    }
    # The pinned baseline payloads (#287 F7): G0 checks them before a run, but
    # --json must not be able to replace one at write time either. Named here
    # so the refusal does not depend on git being able to list tracked files.
    for name in (
        "unscoped.json",
        "oracle.json",
        "wrong-ops.json",
        "wrong-reference.json",
        "wrong-usage.json",
        "degenerate.json",
        "sensitivity-2way.json",
        "sensitivity-long-pdf-ops.json",
        "sensitivity-changelog-usage.json",
        "dense-scoped-ops.json",
    ):
        candidates[_REPO_ROOT / "benchmarks" / "scope-runs" / name] = (
            f"the pinned baseline payload {name}"
        )
    return {path.resolve(): label for path, label in candidates.items()}


def _is_generated_baseline(path: Path) -> bool:
    """True for a tracked ``benchmarks/baseline-*.json`` generated artifact.

    ``--force-json`` is scoped to these documented re-record outputs, so the
    switch cannot become a general licence to overwrite any tracked file.
    """
    return (
        path.parent == (_REPO_ROOT / "benchmarks").resolve()
        and path.name.startswith("baseline-")
        and path.suffix == ".json"
    )


def _inside_repository(path: Path) -> bool:
    """True when *path* is inside this checkout (it could be a tracked file)."""
    try:
        return path.is_relative_to(_REPO_ROOT)
    except OSError:
        return True


def _cleared_by_explicit_switch(
    flag: str,
    target: Path,
    *,
    report: Path,
    force: bool,
    force_json: bool,
) -> bool:
    """True when an explicit re-record switch names *target* for *flag*.

    Two switches exist: ``--answerable-json ... --force`` for the checked-in
    report, and ``--json ... --force-json`` for a generated baseline. Both are
    scoped, so neither can become a general licence to overwrite a tracked
    file.
    """
    if target == report and flag == "--answerable-json" and force:
        return True
    return flag == "--json" and force_json and _is_generated_baseline(target)


def check_output_paths(
    *,
    queries: str | None,
    config: str,
    json_out: str | None,
    answerable_json: str | None,
    answers: str | None,
    cache_dir: str | None,
    prompts: tuple[str, ...] = (),
    readonly: bool = False,
    force: bool = False,
    force_json: bool = False,
) -> None:
    """Refuse output paths that alias an input or each other (PR #166 review).

    The checked-in report is a published answerable artifact: it is replaced
    only by ``--answerable-json`` with an explicit ``--force`` re-record, never
    by a run that forgot to override the default and never by ``--json``.
    ``--judge-cache-readonly`` writes no answerable report at all, so it cannot
    touch the artifact either. Every output file is compared by resolved path
    against every input, so neither can point at the gold answers, the
    queries, the config, a prompt or the cache directory. The ``--json`` guard
    applies even without ``--answerable``: that run reads the default gold
    answers too, and ``--force`` is the answerable re-record switch, not a
    licence to overwrite the report with a schema-1.3 retrieval payload.

    ``--force-json`` is the matching explicit switch for ``--json``: the
    generated ``benchmarks/baseline-*.json`` files are tracked on purpose and
    the documented commands replace them, so an operator may say so. It is
    scoped to that path pattern and never unlocks any other tracked file or the
    reviewed artifacts on the static list (finding J2).

    The guard fails closed inside this checkout: the reviewed artifacts are
    refused from a static list that does not need git, and when the tracked-file
    set cannot be determined, an output inside the repository is refused unless
    the static list or an explicit switch cleared it. An output outside the
    repository cannot alias a tracked file of this checkout, so it is still
    written in a git-less tree (finding J3).
    """
    report = Path(DEFAULT_ANSWERABLE_JSON).resolve()
    tracked = _tracked_paths()
    protected = _statically_protected_paths()

    outputs: list[tuple[str, Path]] = []
    if json_out:
        outputs.append(("--json", _canonical(json_out)))
    if answerable_json and not readonly:
        outputs.append(
            ("--answerable-json", _canonical(answerable_json))
        )

    # Only the answerable output may ever target the checked-in report.
    # --force exists to re-record an answerable run, so a retrieval payload at
    # that path is always refused, even with --force: the schema-1.3 write
    # would land in main() before the answerable payload and destroy the
    # reviewed artifact.
    # The static list protects the reviewed artifacts even when git cannot be
    # queried, so the rule cannot fail open in a tarball or a container.
    for flag, target in outputs:
        if target not in protected:
            continue
        if _cleared_by_explicit_switch(
            flag, target, report=report, force=force, force_json=force_json
        ):
            continue
        if target == report and flag == "--answerable-json":
            raise SystemExit(
                f"error: {flag} would replace the checked-in report "
                f"({target}); pass --force to re-record it"
            )
        raise SystemExit(
            f"error: {flag} {target} is a tracked file "
            f"({protected[target]}); an output may not replace a checked-in "
            "artifact"
        )

    # Structural rule, independent of which inputs this run happens to
    # override: an output may not point at a file git tracks. The exceptions
    # are the two explicit re-record switches (see the helper above). A
    # cwd-relative default or an overridden --answers cannot widen this.
    #
    # When git cannot be queried the set is unknown, not empty. An output
    # outside this checkout cannot alias a tracked file of this checkout, so
    # it is still written: a scratch path, a container, or a source tarball
    # must not be turned into a dead end (finding J3). An output inside the
    # repository is refused unless the static list or an explicit switch has
    # already cleared it, because the tracked set cannot prove it safe.
    if outputs and tracked is None:
        for flag, target in outputs:
            if not _inside_repository(target):
                continue
            if _cleared_by_explicit_switch(
                flag, target, report=report, force=force, force_json=force_json
            ):
                continue
            raise SystemExit(
                f"error: cannot enumerate the files tracked in {_REPO_ROOT} "
                f"(git unavailable); refusing to write {flag} {target} because "
                "it could overwrite a checked-in artifact"
            )

    # tracked is non-None whenever outputs is non-empty (checked above); when
    # it is None there is nothing left to check.
    if tracked is not None:
        for flag, target in outputs:
            if target not in tracked:
                continue
            if _cleared_by_explicit_switch(
                flag, target, report=report, force=force, force_json=force_json
            ):
                continue
            if target == report and flag == "--answerable-json":
                raise SystemExit(
                    f"error: {flag} would replace the checked-in report "
                    f"({target}); pass --force to re-record it"
                )
            hint = (
                " (pass --force-json to replace a generated baseline)"
                if flag == "--json"
                else ""
            )
            raise SystemExit(
                f"error: {flag} {target} is a tracked file; an output may not "
                f"replace a checked-in artifact{hint}"
            )

    inputs: list[tuple[str, Path]] = [
        ("--config", Path(os.path.expanduser(config)).resolve()),
    ]
    if queries:
        inputs.append(
            ("--queries", Path(os.path.expanduser(queries)).resolve())
        )
    if answers:
        inputs.append(
            ("--answers", Path(os.path.expanduser(answers)).resolve())
        )
    for prompt in prompts:
        inputs.append(("answerable prompt", Path(prompt).resolve()))
    cache_path = (
        Path(os.path.expanduser(cache_dir)).resolve() if cache_dir else None
    )

    seen: dict[Path, str] = {}
    for flag, out in outputs:
        if out.exists() and out.is_dir():
            raise SystemExit(f"error: {flag} {out} is a directory")
        for in_flag, source in inputs:
            if out == source:
                raise SystemExit(
                    f"error: {flag} {out} is the same file as {in_flag} "
                    f"({source}); an output may not alias an input"
                )
        if cache_path is not None and (
            out == cache_path or cache_path in out.parents
        ):
            raise SystemExit(
                f"error: {flag} {out} is inside the judge cache "
                f"({cache_path}); outputs and the cache must not alias"
            )
        if out in seen:
            raise SystemExit(
                f"error: {flag} and {seen[out]} must be different paths "
                f"({out})"
            )
        seen[out] = flag


def parse_cutoffs(value: str) -> list[int]:
    out: list[int] = []
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            k = int(part)
        except ValueError:
            raise SystemExit(f"error: --cutoffs values must be integers, got {part!r}")
        if k < 1:
            raise SystemExit(f"error: --cutoffs values must be >= 1, got {k}")
        if k not in out:
            out.append(k)
    if not out:
        raise SystemExit("error: --cutoffs must contain at least one integer")
    return sorted(out)


# ---------------------------------------------------------------------------
# Relevance-floor calibration (issue #12)
#
# Reports the top-1 dense cosine similarity for supplied on-topic and off-topic
# queries, per corpus, and the separation point between the two groups. Search
# scores dense hits by cosine similarity, so the floor user-facing knob
# `max_distance` is simply 1 - that similarity. Nothing here is wired into
# defaults: it is a measurement, printed for a human to read.
# ---------------------------------------------------------------------------


def _top1_dense(searcher, query: str, corpora: list[str]) -> dict[str, float | None]:
    """Per-corpus best dense cosine similarity for *query*.

    Uses the corpus index directly rather than Searcher.search(), because the
    latter fuses and re-scores; the floor is applied to raw dense hits before
    fusion, so that is what must be measured.
    """
    vector = searcher.embedder.embed_query(query)
    best: dict[str, float | None] = {}
    for name in corpora:
        hits = searcher.corpora[name].search(vector, top_k=1)
        best[name] = float(hits[0]["raw_score"]) if hits else None
    return best


def calibrate(
    searcher,
    on_topic: list[str],
    off_topic: list[str],
) -> dict:
    """Measure on-topic vs off-topic top-1 cosine, per corpus.

    Returns a report dict:
        {"corpora": [{corpus, on_topic: [...], off_topic: [...],
                      on_min, off_max, separation, suggested_max_distance}]}

    ``separation`` is on_min - off_max: positive means the two groups are
    separable at some threshold. ``suggested_max_distance`` is 1 - midpoint of
    that gap (None when the groups are not separable or a side is missing).
    """
    corpus_names = sorted(searcher.corpora.keys())

    per_corpus = []
    for name in corpus_names:
        on_rows = []
        for q in on_topic:
            score = _top1_dense(searcher, q, [name])[name]
            on_rows.append({"query": q, "top1_cosine": score})
        off_rows = []
        for q in off_topic:
            score = _top1_dense(searcher, q, [name])[name]
            off_rows.append({"query": q, "top1_cosine": score})

        on_scores = [r["top1_cosine"] for r in on_rows if r["top1_cosine"] is not None]
        off_scores = [r["top1_cosine"] for r in off_rows if r["top1_cosine"] is not None]
        on_min = min(on_scores) if on_scores else None
        off_max = max(off_scores) if off_scores else None
        separation = (
            on_min - off_max if on_min is not None and off_max is not None else None
        )
        suggested = None
        if separation is not None and separation > 0:
            suggested = round(1.0 - ((on_min + off_max) / 2.0), 4)

        per_corpus.append({
            "corpus": name,
            "on_topic": on_rows,
            "off_topic": off_rows,
            "on_min": on_min,
            "off_max": off_max,
            "separation": separation,
            "suggested_max_distance": suggested,
        })

    return {"corpora": per_corpus}


def print_calibration(report: dict) -> None:
    print()
    print("=" * 64)
    print("Relevance-floor calibration (top-1 dense cosine similarity)")
    print("=" * 64)
    for corpus in report["corpora"]:
        print(f"\n  [{corpus['corpus']}]")
        for row in corpus["on_topic"]:
            score = row["top1_cosine"]
            shown = "none" if score is None else f"{score:+.4f}"
            print(f"    on-topic   {shown:>9}  {row['query'][:48]}")
        for row in corpus["off_topic"]:
            score = row["top1_cosine"]
            shown = "none" if score is None else f"{score:+.4f}"
            print(f"    off-topic  {shown:>9}  {row['query'][:48]}")

        on_min, off_max = corpus["on_min"], corpus["off_max"]
        if on_min is None or off_max is None:
            print("    separation: not measurable (one side returned no hits)")
            continue
        gap = corpus["separation"]
        print(f"    on-topic min : {on_min:+.4f}")
        print(f"    off-topic max: {off_max:+.4f}")
        if gap > 0:
            print(f"    separation   : {gap:+.4f}  (separable)")
            suggested = corpus["suggested_max_distance"]
            print(f"    midpoint max_distance: {suggested:g} (1 - cosine)")
        else:
            print(f"    separation   : {gap:+.4f}  (overlap: no single threshold separates them)")
    print()


def _preflight_dimensions(searcher) -> None:
    """Raise SystemExit if any loaded FAISS dimension mismatches the embedder."""
    expected = searcher.embedder.dimensions
    for name, corpus_idx in searcher.corpora.items():
        corpus_idx._load()
        if corpus_idx._faiss_index is not None and corpus_idx._faiss_index.ntotal > 0:
            actual = corpus_idx._faiss_index.d
            if actual != expected:
                raise SystemExit(
                    f"error: corpus '{name}' FAISS dimension ({actual}) does not match "
                    f"embedder dimension ({expected}). Re-index this corpus with the "
                    "same --config and --model/--dimensions used for this run, adding "
                    "--reindex."
                )





def _stable_path(text: str) -> str:
    """The path with scratch and home roots replaced, so a payload can be committed.

    Longest root first, so a directory is tokenised before a file inside it.
    ``/home/<user>/...`` and ``/tmp/...`` are the two shapes a benchmark run
    produces here; a relative path is already stable and comes back unchanged.
    """
    roots = (
        (str(_REPO_ROOT), "<repo>"),
        (str(Path.home()), "<home>"),
        ("/tmp/", "<tmp>/"),
    )
    for root, token in sorted(roots, key=lambda pair: -len(pair[0])):
        if text.startswith(root):
            return token + text[len(root):]
    return text


def scrub_scope_paths(payload: dict) -> dict:
    """Tokenise this machine's paths everywhere in the payload; drop generated_at.

    A payload committed as a record (#269's and #287's runs) must not carry the
    operator's home directory or a scratch data_dir: the record is of the
    *measurement*, not of the machine. Every metric is untouched — only path
    strings are rewritten, and a `*_sha256` is never touched because it is a
    digest of bytes, not a path. Each rewrite is reported on stderr so the edit
    is visible rather than silent. `generated_at` is dropped for the same reason
    `verify-r3` removes it before comparing two runs: it is the only field that
    differs between two identical runs.
    """
    def walk(node):
        if isinstance(node, dict):
            return {
                key: (
                    value if key.endswith("_sha256")
                    else walk(value)
                )
                for key, value in node.items()
            }
        if isinstance(node, list):
            return [walk(item) for item in node]
        if isinstance(node, str):
            if node.startswith("/"):
                stable = _stable_path(node)
                if stable != node:
                    print(f"scrub: {node} -> {stable}", file=sys.stderr)
                return stable
            return node
        return node

    payload.pop("generated_at", None)
    return walk(payload)


def _file_sha256(path: Path) -> str | None:
    """The file's sha256, or ``None`` when it cannot be read."""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


PARTITION_MEAN_FLOOR = 1.5


PLAN_ROW_KEYS = frozenset({
    "query", "query_idx", "query_sha256", "chosen_member", "chosen_document",
    "score", "margin", "abstain", "abstain_reason", "weighting",
    "rationale_sha256", "taxonomy_sha256", "candidates",
})


def load_scope_plan(path: str, queries: list[dict]) -> dict:
    """Read arm 3's plan file and check it against the loaded golden set (#287).

    The plan is the selector's recorded output (``tools/select_scope.py``). It
    is refused — ``SystemExit``, no JSON written — when:

    * it carries an ``expect`` key anywhere (the plan is a scope decision, and a
      plan that also carries the answer is an oracle written down),
    * its row list differs in length or order from the golden set,
    * a row's ``query_sha256`` does not match the loaded query, or
    * its ``rationale_sha256``/``taxonomy_sha256`` are absent or differ from the
      loaded files, or
    * a row is not the selector's decision for that query under the plan's
      weighting: every ``chosen_member``, ``score``, ``margin`` and abstention
      is recomputed from the query text and the rationale, so a hand-written
      plan cannot substitute its own members (review F4).

    Returns ``{query_idx: member-or-None}`` plus the header fields the payload
    records.
    """
    plan_path = Path(os.path.expanduser(path))
    if not plan_path.is_file():
        raise SystemExit(f"error: --scope-plan not found: {path}")
    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"error: --scope-plan is not JSON: {exc}")
    if not isinstance(plan, dict):
        raise SystemExit("error: --scope-plan must be a JSON object")
    if "expect" in plan:
        raise SystemExit(
            "error: --scope-plan carries an 'expect' key: a plan that also "
            "carries the expected file is an oracle in a new coat"
        )
    selections = plan.get("selections")
    if not isinstance(selections, list):
        raise SystemExit("error: --scope-plan has no 'selections' list")
    if len(selections) != len(queries):
        raise SystemExit(
            f"error: --scope-plan has {len(selections)} rows, the golden set "
            f"has {len(queries)}; the plan must cover the same rows in the "
            "same order"
        )

    members: dict[int, str | None] = {}
    for index, (selection, query) in enumerate(zip(selections, queries), start=1):
        if not isinstance(selection, dict):
            raise SystemExit(f"error: --scope-plan row {index} is not an object")
        unknown = set(selection) - PLAN_ROW_KEYS
        if unknown:
            named = ", ".join(sorted(unknown))
            raise SystemExit(
                f"error: --scope-plan row {index} has unknown key(s) {named}"
            )
        if "expect" in selection:
            raise SystemExit(
                f"error: --scope-plan row {index} carries 'expect'; the plan "
                "records a scope decision and must not carry the answer"
            )
        digest = hashlib.sha256(query["query"].encode("utf-8")).hexdigest()
        if selection.get("query_sha256") != digest:
            raise SystemExit(
                f"error: --scope-plan row {index} does not match the golden "
                f"set's query #{index}; the plan and the questions disagree"
            )
        if selection.get("abstain"):
            members[index] = None
            continue
        chosen = selection.get("chosen_member")
        if not isinstance(chosen, str) or not chosen.strip():
            raise SystemExit(
                f"error: --scope-plan row {index} is neither abstaining nor a "
                "member id"
            )
        members[index] = chosen.strip()

    golden_dir = Path(__file__).resolve().parent.parent / "benchmarks" / "fixture"
    rationale_path = golden_dir / "domains.rationale.yaml"
    taxonomy_path = golden_dir / "domains.yaml"
    for key, filename, expected_path in (
        ("rationale_sha256", "domains.rationale.yaml", rationale_path),
        ("taxonomy_sha256", "domains.yaml", taxonomy_path),
    ):
        recorded = plan.get(key)
        if not isinstance(recorded, str):
            raise SystemExit(
                f"error: --scope-plan has no {key}; the plan must be bound to "
                f"the loaded {filename} by digest"
            )
        expected = _file_sha256(expected_path)
        if expected is not None and recorded != expected:
            raise SystemExit(
                f"error: --scope-plan {key} {recorded} != the loaded "
                f"{filename} {expected}; the plan was made against another "
                "taxonomy or rationale"
            )

    # The digests above bind the plan to the questions and the rationale, but
    # a plan that carries the right digests can still *assert* any member. The
    # selector is deterministic, so the binding is completed by recomputation:
    # every decision must equal select_scope's output for the same query text,
    # rationale and weighting. A hand-written all-oracle plan is refused here.
    import select_scope

    weighting = plan.get("weighting")
    if weighting not in select_scope.WEIGHTINGS:
        raise SystemExit(
            f"error: --scope-plan weighting {weighting!r} is not one of the "
            f"selector's weightings {sorted(select_scope.WEIGHTINGS)}; the "
            "plan cannot be verified against a selector run"
        )
    if plan.get("selector") not in (None, "tools/select_scope.py"):
        raise SystemExit(
            f"error: --scope-plan selector {plan.get('selector')!r} is not "
            "'tools/select_scope.py'; a scope plan must be the lexical "
            "selector's output"
        )
    try:
        rationale = select_scope.load_rationale(rationale_path)
        member_labels = select_scope.load_taxonomy_labels(taxonomy_path)
    except select_scope.Refusal as exc:
        raise SystemExit(f"error: cannot verify --scope-plan: {exc}")

    for index, (selection, query) in enumerate(zip(selections, queries), start=1):
        chosen = selection.get("chosen_member")
        if chosen is not None and chosen not in member_labels:
            raise SystemExit(
                f"error: --scope-plan row {index} names {chosen!r}, which is "
                "not a non-reserved member id in the loaded taxonomy"
            )
        expected = select_scope.select(query["query"], rationale, weighting)
        recorded_choice = None if selection.get("abstain") else chosen
        if (
            recorded_choice != expected["chosen_member"]
            or bool(selection.get("abstain")) != expected["abstain"]
            or selection.get("score") != expected["score"]
            or selection.get("margin") != expected["margin"]
            or selection.get("abstain_reason") != expected["abstain_reason"]
        ):
            raise SystemExit(
                f"error: --scope-plan row {index} is not the selector's "
                "decision for this query and rationale: the plan says "
                f"chosen_member={chosen!r} abstain="
                f"{bool(selection.get('abstain'))} (score "
                f"{selection.get('score')!r}), tools/select_scope.py with "
                f"weighting {weighting} returns chosen_member="
                f"{expected['chosen_member']!r} abstain={expected['abstain']} "
                f"(score {expected['score']}). A plan is bound to the query "
                "text and the rationale, not trusted as a table."
            )

    return {
        "path": str(plan_path),
        "sha256": _file_sha256(plan_path),
        "weighting": plan.get("weighting"),
        "rows": len(selections),
        "abstentions": sum(1 for value in members.values() if value is None),
        "members": members,
    }


def _corpus_document_members(searcher) -> dict[str, list[frozenset[str]]]:
    """Stored member ids for every document, per corpus, in one read.

    ``pinned_scope_snapshot`` is the same store the scoped search resolves
    against, so the gate counts the documents the run could actually have
    returned, not a re-read of the override file.
    """
    inventory: dict[str, list[frozenset[str]]] = {}
    for name in sorted(searcher.corpora):
        corpus_idx = searcher.corpora[name]
        _snapshot, metadata = corpus_idx.pinned_scope_snapshot()
        members: list[frozenset[str]] = []
        for record in (metadata.get("records") or {}).values():
            if not isinstance(record, dict):
                continue
            stored = record.get("domains")
            ids = (
                {
                    entry.get("id")
                    for entry in stored
                    if isinstance(entry, dict) and entry.get("id")
                }
                if isinstance(stored, list)
                else set()
            )
            members.append(frozenset(ids))
        inventory[name] = members
    return inventory


def _applied_scope(searcher, config_path: str) -> dict:
    """The assignment a generation stores, against the override on disk (#297).

    For every document record in the pinned generation the stored member ids
    (``record["domains"]``) are compared with the ids the override file on
    disk projects for the same walked path. Both sides are digested over the
    same ordered list of ``(relative_path, sorted(ids))`` pairs, so the two
    digests can differ only in the ids, and either can be recomputed by a
    reader holding the payload's ``scope.documents`` map and the file.

    The derivation key is ``record["domains"]`` because it is the only key a
    real generation and the test doubles share: ``assignment_fingerprint`` is
    absent from the doubles and ``provider.fingerprint`` needs a provider.
    ``_corpus_document_members`` already reads the same key for G3, so the two
    gates count the same store.

    Membership, not bytes: an edit that only changes labels or comments does
    not fire (labels are excluded from the assignment digest by design). An
    override key that matches no stored document is invisible here by design:
    ``report_unmatched`` already owns that warning at index time, and the
    comparison mirrors the assigner's verbatim key matching.

    ``evidenced`` is false when the claim cannot be checked at all — a
    taxonomy that cannot be loaded, an override that does not parse, records
    with no comparable path. ``_applied_scope_refusal`` refuses on that for
    the corpora a scope-applying scored row searches (#297 F1): a scope that
    cannot be evidenced must not publish a number, while a corpus no scored
    row searches is reported with a ``warning:`` instead.
    """
    from guaipeca.domains import (
        OVERRIDE_FILENAME,
        DomainConfigError,
        load_overrides,
        load_taxonomy,
        taxonomy_path_for,
    )

    taxonomy = None
    reason = None
    taxonomy_path = taxonomy_path_for(config_path)
    if taxonomy_path is None:
        reason = "there is no config file to resolve a taxonomy beside"
    elif not taxonomy_path.exists():
        reason = f"no taxonomy beside the config (expected {taxonomy_path})"
    else:
        try:
            taxonomy = load_taxonomy(taxonomy_path)
        except DomainConfigError as e:
            reason = str(e)

    corpora: dict[str, dict] = {}
    documents_compared = 0
    mismatched_total = 0
    for name in sorted(searcher.corpora):
        corpus_idx = searcher.corpora[name]
        _snapshot, metadata = corpus_idx.pinned_scope_snapshot()
        records = metadata.get("records") or {}
        stored_documents = metadata.get("documents") or {}
        corpus_root = os.path.expanduser(str(corpus_idx.corpus.path))
        override_path = corpus_idx.index_dir / OVERRIDE_FILENAME
        block = {
            "path": str(override_path),
            "present": override_path.is_file(),
            "evidenced": taxonomy is not None,
            "reason": reason,
            "applied_sha256": None,
            "on_disk_sha256": None,
            "documents": 0,
            "mismatched": 0,
            "mismatches": [],
        }
        overrides = None
        if taxonomy is not None and override_path.is_file():
            try:
                overrides = load_overrides(override_path, taxonomy)
            except DomainConfigError as e:
                block["evidenced"] = False
                block["reason"] = str(e)
        if block["evidenced"]:
            comparable: list[tuple[str, list[str], list[str]]] = []
            for handle, record in records.items():
                if not isinstance(record, dict):
                    continue
                stored_path = (
                    (stored_documents.get(handle) or {}).get("path")
                    or record.get("source_path")
                )
                if not stored_path:
                    continue
                try:
                    relative = os.path.relpath(str(stored_path), corpus_root)
                except ValueError:
                    relative = str(stored_path)
                stored = record.get("domains")
                stored_ids = (
                    sorted(
                        {
                            entry.get("id")
                            for entry in stored
                            if isinstance(entry, dict) and entry.get("id")
                        }
                    )
                    if isinstance(stored, list)
                    else []
                )
                entry = (
                    overrides.documents.get(str(stored_path))
                    if overrides is not None
                    else None
                )
                on_disk_ids = (
                    sorted(set(entry.get("domains") or [])) if entry else []
                )
                comparable.append((relative, stored_ids, on_disk_ids))
            if records and not comparable:
                block["evidenced"] = False
                block["reason"] = (
                    "no stored document record carries a source path to "
                    "compare"
                )
            comparable.sort(key=lambda item: item[0])
            stored_pairs = [[relative, ids] for relative, ids, _ in comparable]
            disk_pairs = [[relative, ids] for relative, _, ids in comparable]
            block["applied_sha256"] = hashlib.sha256(
                json.dumps(stored_pairs, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            block["on_disk_sha256"] = hashlib.sha256(
                json.dumps(disk_pairs, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            block["documents"] = len(comparable)
            block["mismatches"] = [
                {"document": relative, "stored": ids, "on_disk": disk_ids}
                for relative, ids, disk_ids in comparable
                if ids != disk_ids
            ]
            block["mismatched"] = len(block["mismatches"])
        corpora[name] = block
        documents_compared += block["documents"]
        mismatched_total += block["mismatched"]
    return {
        "corpora": corpora,
        "documents": documents_compared,
        "mismatched": mismatched_total,
        "evidenced": all(
            block["evidenced"] for block in corpora.values()
        ),
    }


def _applied_scope_refusal(
    applied: dict, scoped_corpora: set[str] | None = None
) -> str | None:
    """The G4 refusal when a scored corpus disagrees with the override (#297).

    Two shapes, one refusal: membership that disagrees (naming the pages) and
    membership that cannot be read at all. Both exit 1 before the table and
    before the JSON, because either way the payload would claim a provenance
    the numbers were not scored under.

    ``scoped_corpora`` is the set ``_scope_applying_corpora`` resolved: only a
    corpus a scope-applying scored row searches can refuse the run. ``None``
    keeps the deployment-wide scope for a caller that has no golden set at
    hand; ``main`` always passes the narrowed set.
    """
    gated = (
        set(applied["corpora"])
        if scoped_corpora is None
        else set(applied["corpora"]) & set(scoped_corpora)
    )
    unevidenced = [
        (name, block)
        for name, block in sorted(applied["corpora"].items())
        if name in gated and not block["evidenced"]
    ]
    if unevidenced:
        named = "; ".join(
            f"{name}: {block['reason']}" for name, block in unevidenced
        )
        return (
            "error: G4 refuses this run: the applied domain assignment cannot "
            f"be evidenced ({named}). A scoped run must prove its numbers were "
            "scored under the override it names; this one cannot. Re-run with "
            "--reindex to rebuild the generation under the current taxonomy "
            "and override, or restore the files the generation was built "
            "from."
        )
    disagreeing = [
        (name, block)
        for name, block in sorted(applied["corpora"].items())
        if name in gated and block["mismatched"]
    ]
    if not disagreeing:
        return None
    parts = []
    for name, block in disagreeing:
        examples = []
        for mismatch in block["mismatches"][:3]:
            stored = ", ".join(mismatch["stored"]) or "nothing"
            if not block["present"]:
                on_disk = "nothing (the file is absent)"
            elif mismatch["on_disk"]:
                on_disk = ", ".join(mismatch["on_disk"])
            else:
                on_disk = "nothing for it"
            examples.append(
                f"{mismatch['document']}: stored {stored}, the override names "
                f"{on_disk}"
            )
        more = (
            f"; and {block['mismatched'] - 3} more"
            if block["mismatched"] > 3
            else ""
        )
        parts.append(
            f"{name}: {block['mismatched']} of {block['documents']} stored "
            f"document records disagree with {block['path']} "
            f"(e.g. {'; '.join(examples)}{more})"
        )
    return (
        "error: G4 refuses this run: the generation was built from a "
        "different domain override than the one on disk. "
        + " | ".join(parts)
        + ". The numbers this run would print were scored from the stored "
        "assignment while the payload would name the file on disk. Re-run "
        "with --reindex to rebuild the generation under the current override, "
        "or restore the override the generation was built from."
    )


def _applied_scope_notes(applied: dict, scoped_corpora: set[str]) -> list[str]:
    """``warning:`` lines for the corpora G4 deliberately did not gate (#297).

    A corpus no scope-applying scored row searches cannot refuse the run: no
    printed number depends on its override. It is still reported, because an
    operator who edits one override per deployment should hear that another
    corpus's file no longer loads. ``_scope_provenance`` marks the same
    corpora ``override.applied: "not-evaluated"`` so the payload does not
    read the absence of a comparison as "nothing was applied".
    """
    notes = []
    for name, block in sorted(applied["corpora"].items()):
        if name in scoped_corpora:
            continue
        if not block["evidenced"]:
            notes.append(
                f"warning: G4 did not evaluate corpus '{name}': its override "
                f"cannot be evidenced ({block['reason']}); no scope-applying "
                "scored row searches it, so this run does not depend on it"
            )
        elif block["mismatched"]:
            notes.append(
                f"warning: G4 did not evaluate corpus '{name}': "
                f"{block['mismatched']} of {block['documents']} stored "
                f"document records disagree with {block['path']}; no "
                "scope-applying scored row searches it, so this run does not "
                "depend on it"
            )
    return notes


def _row_scope(query, index: int, flag_domains, scope_plan):
    """The scope one scored row's search is narrowed to, or None (unscoped).

    Same precedence as the scoped search (#287): the flag, then the plan,
    then the row field. An abstaining plan row is unscoped.
    """
    if flag_domains is not None:
        return list(flag_domains)
    if scope_plan is not None:
        member = scope_plan["members"].get(index)
        return [member] if member is not None else None
    return query.get("domains")


def _scoped_row_count(queries: list[dict], flag_domains, scope_plan) -> int:
    """How many scored rows a run actually narrows to a scope."""
    return sum(
        1
        for index, query in enumerate(queries, start=1)
        if query["expect"]
        and _row_scope(query, index, flag_domains, scope_plan) is not None
    )


def _scope_applying_corpora(
    searcher, queries: list[dict], flag_domains, scope_plan
) -> set[str]:
    """The corpora that a scope-applying scored row searches (#297 F1).

    G4 used to gate every corpus in the searcher, so corpus B's unloadable
    override refused a correct run that only scored corpus A. The narrowed
    rule refuses only for the corpora this set names. A row's corpora are its
    ``corpus:`` field resolved by ``_row_corpora``; when the row has no
    ``corpus:`` field, **every** corpus applies, because scoring passes
    ``corpora=None`` and the searcher then searches the whole deployment.
    That clause is load-bearing: a narrowing that reads only literal
    ``corpus:`` values would leave those rows out and could turn an
    unloadable override into a false green.

    The narrowing loses three things the deployment-wide check had, stated
    here so a later reader does not restore them by accident:

    * the deployment-wide tripwire: a scoped eval no longer refuses because a
      corpus it does not score is inconsistent, so it is no longer a
      whole-deployment consistency check; a ``warning:`` is the tripwire now;
    * the invariant that every published ``membership`` block is a real
      comparison: an unevidenced corpus publishes ``applied:
      "not-evaluated"`` instead, because the old all-``null`` block would read
      as "nothing was applied" when the truth is "nobody looked";
    * one more row->corpora resolution: this helper, scoring's use of
      ``_row_corpora`` and G3's are the three sites, and they must not drift.
    """
    covered: set[str] = set()
    for index, query in enumerate(queries, start=1):
        if not query["expect"]:
            continue
        if _row_scope(query, index, flag_domains, scope_plan) is None:
            continue
        names = _row_corpora(query)
        if names is None:
            covered.update(searcher.corpora)
        else:
            covered.update(names)
    return covered


def partition_gate(
    searcher,
    queries: list[dict],
    flag_domains: list[str] | None,
    scope_plan: dict | None = None,
) -> dict | None:
    """G3: refuse a partition that keeps exactly one document per row (#269).

    G3's target is the target leg's tautology at document grain: when every
    scored row's scope keeps exactly one corpus document, the scoped search is
    not filtering candidates, it is selecting the expected file. The gate
    counts documents from the generation the searcher has pinned (the
    ``pinned_scope_snapshot`` records, not the override text) and resolves the
    per-row scope exactly as ``_evaluate_mode_inner`` does: the flag wins over
    the row field.

    The gate is deliberately narrow, and the limit is stated here so it is not
    mistaken for completeness: it refuses when *all* scored rows keep exactly
    one document, and when any scoped row keeps none. Every other partition —
    including one with an unscoped row — passes and must be judged from the
    published histogram. The two refusal shapes are the ones a document count
    settles by itself: the uniform lookup a one-document-per-member taxonomy
    produces, and a row whose scope matches nothing and therefore measures an
    empty set. Everything else is reported rather than certified: a document
    count alone cannot tell whether a two-document scope filters or is a coin
    flip between the expected file and its only competitor.

    Returns ``None`` when the searcher holds no stored document records, so the
    caller can say the gate could not be evaluated instead of passing it
    silently. Otherwise returns per-row counts, the histogram, the mean over
    scoped rows, and ``fires``.
    """
    inventory = _corpus_document_members(searcher)
    total_documents = sum(len(members) for members in inventory.values())
    if total_documents == 0:
        return None

    rows = []
    for q_index, query in enumerate(queries, start=1):
        if not query["expect"]:
            continue
        scope = _row_scope(query, q_index, flag_domains, scope_plan)
        names = _row_corpora(query) or list(inventory)
        if scope is None:
            rows.append(
                {"query": query["query"], "scope": None, "documents": None}
            )
            continue
        wanted = set(scope)
        count = sum(
            1
            for name in names
            for members in inventory.get(name, [])
            if members & wanted
        )
        rows.append(
            {"query": query["query"], "scope": list(scope), "documents": count}
        )

    counts = [row["documents"] for row in rows if row["documents"] is not None]
    histogram = Counter(counts)
    mean = sum(counts) / len(counts) if counts else 0.0
    fires = bool(rows) and len(counts) == len(rows) and all(
        count == 1 for count in counts
    )
    return {
        "rows": rows,
        "histogram": dict(sorted(histogram.items())),
        "mean": mean,
        "scored_rows": len(rows),
        "scoped_rows": len(counts),
        "fires": fires,
    }


def format_partition_gate(gate: dict) -> str:
    """One line: the G3 histogram and its mean, published either way."""
    parts = []
    for count, row_count in gate["histogram"].items():
        document_word = "document" if count == 1 else "documents"
        row_word = "row" if row_count == 1 else "rows"
        parts.append(f"{count} {document_word}: {row_count} {row_word}")
    if not parts:
        return "G3 partition gate: no scored rows to judge"
    return (
        "G3 partition gate: in-scope documents per scored row: "
        + "; ".join(parts)
        + f"; mean {gate['mean']:.2f}"
    )


def _scope_provenance(
    searcher,
    *,
    config_path: str,
    queries_path: str,
    queries: list[dict],
    effective_modes: list[str],
    scope_plan: dict | None = None,
    applied: dict | None = None,
    scored_corpora: set[str] | None = None,
) -> dict:
    """Identity of the snapshot and the partition a scoped run used (#269, T6).

    Built only when a scope is active, so a flag-off ``--json`` payload stays
    byte-identical. Everything here is read from the stores the search used:
    ``pinned_scope_snapshot`` returns the generation's records with the chunk
    snapshot. ``search.hybrid`` is the effective per-call ``hybrid=`` argument
    of the reports that ran, not ``searcher.config.search.hybrid`` (the
    configured default), and ``search.modes`` names those effective modes;
    ``hybrid`` is ``None`` when they disagree, because a mixed dense/hybrid
    payload has no single value and reporting the config default would
    mislabel the dense arm. The other ``search.*`` fields are the resolved
    config values in force. The golden-set digest is computed here on the
    scoped path even without ``--answerable``; ``rows_sha256`` excludes the
    per-row scope column so the unscoped and oracle fixtures can be shown to
    carry the same questions.

    ``applied`` is the value ``main`` computed once before scoring (#297), so
    the gate and the payload cannot disagree; a direct caller that omits it
    gets the same computation here. The membership block is the assertion:
    ``applied_sha256`` is recomputed from the stored records and
    ``on_disk_sha256`` from the override file, both over the same ordered
    document list, so a written payload that shows them equal states that the
    generation's assignment is the file the payload names.

    ``scored_corpora`` is the narrowed G4 set (``_scope_applying_corpora``).
    A corpus outside it gets ``override.applied: "not-evaluated"`` and no
    ``membership`` block: the run does not vouch for it, and an all-``null``
    comparison block would read as "nothing was applied" when the truth is
    "the gate did not look". ``None`` keeps every corpus gated, for the
    direct callers that have no golden set at hand.
    """
    from guaipeca.domains import (
        OVERRIDE_FILENAME,
        load_taxonomy,
        taxonomy_path_for,
    )

    if applied is None:
        applied = _applied_scope(searcher, config_path)

    corpora: dict[str, dict] = {}
    scope_documents: dict[str, dict[str, dict]] = {}
    for name in sorted(searcher.corpora):
        corpus_idx = searcher.corpora[name]
        snapshot, metadata = corpus_idx.pinned_scope_snapshot()
        chunks, faiss_index, _bm25 = snapshot
        records = metadata.get("records") or {}
        documents = metadata.get("documents") or {}
        corpus_root = os.path.expanduser(str(corpus_idx.corpus.path))
        files: dict[str, str | None] = {}
        per_document: dict[str, dict] = {}
        for handle, record in records.items():
            if not isinstance(record, dict):
                continue
            stored_path = (
                (documents.get(handle) or {}).get("path")
                or record.get("source_path")
            )
            if not stored_path:
                continue
            try:
                relative = os.path.relpath(str(stored_path), corpus_root)
            except ValueError:
                relative = str(stored_path)
            files[relative] = record.get("sha256")
            stored = record.get("domains")
            per_document[relative] = {
                "domains": [
                    {
                        "id": entry.get("id"),
                        "taxonomy_version": entry.get("taxonomy_version"),
                        "provenance": entry.get("provenance"),
                    }
                    for entry in stored
                    if isinstance(entry, dict)
                ]
                if isinstance(stored, list)
                else [],
            }
        override_path = corpus_idx.index_dir / OVERRIDE_FILENAME
        override_block = {
            "path": str(override_path),
            # Unchanged meaning (#297): the bytes of the file present at
            # report time. The applied claim gets its own name, membership.
            "sha256": _file_sha256(override_path),
        }
        membership = applied["corpora"].get(name)
        if membership is not None and (
            scored_corpora is None or name in scored_corpora
        ):
            override_block["applied"] = "evaluated"
            override_block["membership"] = {
                "applied_sha256": membership["applied_sha256"],
                "on_disk_sha256": membership["on_disk_sha256"],
                "documents": membership["documents"],
                "mismatched": membership["mismatched"],
            }
        else:
            override_block["applied"] = "not-evaluated"
            if membership is not None and not membership["evidenced"]:
                override_block["applied_reason"] = membership["reason"]
        corpora[name] = {
            "generation": metadata.get("generation"),
            "chunks": len(chunks),
            "vectors": int(getattr(faiss_index, "ntotal", 0) or 0),
            "search": {
                "hybrid": (
                    effective_modes[0] == "hybrid"
                    if len(effective_modes) == 1
                    else None
                ),
                "modes": list(effective_modes),
                "bm25_weight": searcher.config.search.bm25_weight,
                "dense_weight": searcher.config.search.dense_weight,
                "rrf_k": searcher.config.search.rrf_k,
                "toc_rerank": bool(searcher.config.search.toc_rerank),
                "max_chars": searcher.config.search.max_chars,
            },
            "files_sha256": files,
            "override": override_block,
        }
        scope_documents[name] = per_document

    taxonomy_block = None
    taxonomy_path = taxonomy_path_for(config_path)
    if taxonomy_path is not None:
        taxonomy_block = {
            "path": str(taxonomy_path),
            "sha256": _file_sha256(taxonomy_path),
        }
        if taxonomy_path.exists():
            try:
                taxonomy = load_taxonomy(taxonomy_path)
            except Exception:
                taxonomy = None
            if taxonomy is not None:
                taxonomy_block["version"] = taxonomy.version
                taxonomy_block["ids"] = sorted(taxonomy.ids)

    canonical_rows = [
        {
            "query": query["query"],
            "corpus": query["corpus"],
            "expect": query["expect"],
            "notes": query["notes"],
            "kind": query["kind"],
            "evidence_grain": query["evidence_grain"],
        }
        for query in queries
    ]
    golden_path = _canonical(queries_path)
    # The arm's plan, when one decided the scope (#287): its path, digest and
    # weighting, so the payload says which decision it measured.
    plan_block = None
    if scope_plan is not None:
        plan_block = {
            "path": scope_plan["path"],
            "sha256": scope_plan["sha256"],
            "weighting": scope_plan["weighting"],
            "rows": scope_plan["rows"],
            "abstentions": scope_plan["abstentions"],
        }

    return {
        "corpora": corpora,
        "scope": {
            "taxonomy": taxonomy_block,
            "documents": scope_documents,
            **({"plan": plan_block} if plan_block is not None else {}),
        },
        "golden_set": {
            "path": str(golden_path),
            "sha256": _file_sha256(golden_path),
            "rows_sha256": hashlib.sha256(
                json.dumps(
                    canonical_rows,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest(),
        },
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Measure Guaipeca retrieval quality (recall@k / MRR / NDCG).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    ap.add_argument("--config", default="~/.guaipeca/guaipeca.yaml",
                    help="Guaipeca config (default: ~/.guaipeca/guaipeca.yaml)")
    ap.add_argument("--queries", default=None,
                    help="Golden query set (.yaml or .json)")
    ap.add_argument("--cutoffs", "--top-k", dest="cutoffs", default="5,10",
                    type=parse_cutoffs,
                    help="Comma-separated k values to report, e.g. 5,10 (default: 5,10). "
                         "--top-k is a deprecated alias.")
    ap.add_argument("--budget-chars", dest="budget_chars", type=int, default=None,
                    help="Character budget for recall@budget (default: "
                         "search.max_chars from config)")
    ap.add_argument("--modes", default="dense,bm25,hybrid",
                    help="Comma-separated modes: dense,bm25,hybrid "
                         "(default: dense,bm25,hybrid)")
    ap.add_argument("--domains", default=None,
                    help="Comma-separated domain ids applied to every query "
                         "(overrides each row's domains: field). Refused with "
                         "bm25, which takes no scope parameters and exits 1 "
                         "with no table or --json written (use --modes "
                         "dense,hybrid or --modes hybrid); a scoped run also "
                         "passes the G3 gate, which can exit 1, and when it "
                         "refuses no table and no --json file are written — "
                         "see benchmarks/README.md")
    ap.add_argument("--scope-plan", dest="scope_plan", default=None,
                    help="Arm 3 (#287): a selector's recorded plan "
                         "(tools/select_scope.py --json output). Each row's "
                         "chosen_member becomes that row's scope; an "
                         "abstaining row runs unscoped and says so. Refused "
                         "(exit 1, no JSON) when the plan's rows differ from "
                         "the golden set, when its rationale/taxonomy digest "
                         "differs from the loaded files, when it carries "
                         "'expect', or with bm25 — the same refusal --domains "
                         "gets")
    ap.add_argument("--toc-rerank", action="store_true",
                    help="Also evaluate with toc_rerank enabled")
    ap.add_argument("--json", dest="json_out", default=None,
                    help="Write full results as JSON to this path")
    ap.add_argument("--record-results", action="store_true",
                    help="Record one evidence row per returned result under "
                         "each per_query entry and bump schema_version to 1.4. "
                         "Off by default; a flag-off report is unchanged")
    ap.add_argument("--answerable", action="store_true",
                    help="Also run the pipeline answerable pass (answerer -> "
                         "judge) over the delivered context and write an "
                         "answerable/1 report")
    ap.add_argument("--answers", default=DEFAULT_ANSWERS_PATH,
                    help="Gold answers YAML for --answerable "
                         f"(default: {DEFAULT_ANSWERS_PATH})")
    ap.add_argument("--answerable-json", default=DEFAULT_ANSWERABLE_JSON,
                    help="Write the answerable/1 report here "
                         f"(default: {DEFAULT_ANSWERABLE_JSON}); the checked-in "
                         "default is only replaced with --force")
    ap.add_argument("--scrub-paths", action="store_true",
                    help="Tokenise this machine's absolute paths (<repo>, "
                         "<home>, <tmp>) everywhere in the --json payload and "
                         "drop generated_at, so the payload can be committed "
                         "as a record (#269's and #287's scope runs). Metrics "
                         "and every *_sha256 are untouched; each rewrite is "
                         "reported on stderr.")
    ap.add_argument("--force", action="store_true",
                    help="Allow --answerable-json to replace the checked-in "
                         "answerable report; this is the explicit re-record "
                         "switch, and it never applies to --json")
    ap.add_argument("--force-json", action="store_true",
                    help="Allow --json to replace a generated "
                         "benchmarks/baseline-*.json file; it never applies "
                         "to any other tracked file nor to the reviewed "
                         "answerable or gold artifacts")
    ap.add_argument("--answerer-cmd", default=None,
                    help="Answerer command; one JSON object in/out on "
                         "stdin/stdout (required unless --judge-cache-readonly)")
    ap.add_argument("--answerer-id", default=None,
                    help="Answerer label recorded in the report, e.g. "
                         "'provider:model@temp0'")
    ap.add_argument("--judge-cmd", default=None,
                    help="Judge command; one JSON object in/out on "
                         "stdin/stdout (required unless --judge-cache-readonly)")
    ap.add_argument("--judge-id", default=None,
                    help="Judge label recorded in the report, e.g. "
                         "'provider:model@temp0'")
    ap.add_argument("--judge-cache", default=None,
                    help="Cache directory for both stages (required with "
                         "--answerable)")
    ap.add_argument("--judge-cache-readonly", action="store_true",
                    help="Replay from --judge-cache only: never run a command; "
                         "a cache miss is an error")
    ap.add_argument("--cmd-timeout", type=float, default=float(ea.DEFAULT_CMD_TIMEOUT),
                    help="Seconds before an answerer/judge command is killed "
                         f"(default: {ea.DEFAULT_CMD_TIMEOUT})")
    ap.add_argument("--answerable-top-k", type=int, default=DEFAULT_ANSWERABLE_TOP_K,
                    help="Results the answerable pass may deliver from, so the "
                         "character budget binds instead of the retrieval cutoff "
                         f"(default: {DEFAULT_ANSWERABLE_TOP_K})")
    ap.add_argument("--calibrate", action="store_true",
                    help="Report top-1 dense cosine for on/off-topic queries and the separation")
    ap.add_argument("--on-topic", action="append", default=[],
                    help="On-topic query for --calibrate (repeatable)")
    ap.add_argument("--off-topic", action="append", default=[],
                    help="Off-topic query for --calibrate (repeatable)")
    ap.add_argument("--model", default=None,
                    help="Override embedding model (builds isolated eval index)")
    ap.add_argument("--dimensions", type=int, default=None,
                    help="Override embedding dimensions (used with --model)")
    ap.add_argument("--reindex", action="store_true",
                    help="Force re-index before evaluating")
    ap.add_argument("--verbose", "-v", action="store_true")
    args = ap.parse_args(argv)

    # Import here so --help works without the package installed.
    from guaipeca.config import GuaipecaConfig
    from guaipeca.converter import Converter
    from guaipeca.embedding import EmbeddingService
    from guaipeca.search import Searcher

    if not args.calibrate and not args.queries:
        raise SystemExit("error: --queries is required unless --calibrate is used")
    if args.dimensions and not args.model:
        raise SystemExit("error: --dimensions requires --model")
    if args.budget_chars is not None:
        if args.calibrate:
            raise SystemExit(
                "error: --budget-chars cannot be used with --calibrate"
            )
        if args.budget_chars < 1:
            raise SystemExit(
                f"error: --budget-chars must be >= 1, got {args.budget_chars}"
            )

    # Validate the golden set before touching any index: a typo'd --queries
    # must not trigger an index build in the configured data_dir.
    queries = None
    if not args.calibrate:
        queries = load_golden_set(args.queries)
        if not queries:
            raise SystemExit("error: golden set is empty")

    # Answerable wiring: validate every input before any index work. A bad
    # answers file, a missing command or an empty id must fail before an index
    # build, not after the expensive part of the run.
    answers = None
    answerer_prompt = None
    judge_prompt = None
    cache_dir = None
    answers_sha256 = None
    golden_set_sha256 = None
    if args.judge_cache_readonly and not args.answerable:
        raise SystemExit("error: --judge-cache-readonly requires --answerable")
    if args.answerable:
        if args.calibrate:
            raise SystemExit("error: --answerable cannot be used with --calibrate")
        if not args.answerable_json:
            raise SystemExit("error: --answerable-json must not be empty")
        if not args.answerer_id or not args.answerer_id.strip():
            raise SystemExit("error: --answerable requires a non-empty --answerer-id")
        if not args.judge_id or not args.judge_id.strip():
            raise SystemExit("error: --answerable requires a non-empty --judge-id")
        if not args.judge_cache:
            raise SystemExit("error: --answerable requires --judge-cache")
        if not math.isfinite(args.cmd_timeout) or args.cmd_timeout <= 0:
            raise SystemExit(
                "error: --cmd-timeout must be a finite number > 0, "
                f"got {args.cmd_timeout!r}"
            )
        if args.answerable_top_k < 1:
            raise SystemExit(
                "error: --answerable-top-k must be >= 1, "
                f"got {args.answerable_top_k}"
            )

        answers = ea.load_answers(args.answers)
        ea.check_answers_cover_golden(answers, queries, args.answers)
        answers_path = ea.canonical_path(args.answers)
        golden_path = ea.canonical_path(args.queries)
        answers_sha256 = ea.sha256_text(
            answers_path.read_text(encoding="utf-8")
        )
        golden_set_sha256 = ea.sha256_text(
            golden_path.read_text(encoding="utf-8")
        )

        cache_dir = os.path.expanduser(str(args.judge_cache))
        if args.judge_cache_readonly:
            if not Path(cache_dir).is_dir():
                raise SystemExit(
                    f"error: --judge-cache-readonly requires an existing cache "
                    f"directory: {cache_dir}"
                )
        else:
            if not args.answerer_cmd or not args.answerer_cmd.strip():
                raise SystemExit(
                    "error: --answerable requires --answerer-cmd unless "
                    "--judge-cache-readonly is set"
                )
            if not args.judge_cmd or not args.judge_cmd.strip():
                raise SystemExit(
                    "error: --answerable requires --judge-cmd unless "
                    "--judge-cache-readonly is set"
                )

        for prompt_path in (ANSWERER_PROMPT_PATH, JUDGE_PROMPT_PATH):
            if not prompt_path.is_file():
                raise SystemExit(
                    f"error: answerable prompt not found: {prompt_path}"
                )
        answerer_prompt = ANSWERER_PROMPT_PATH.read_text(encoding="utf-8")
        judge_prompt = JUDGE_PROMPT_PATH.read_text(encoding="utf-8")

    # Output-path safety runs before any index work: a collision with an
    # input, with the other output or with the checked-in artifact must not
    # cost a build, and must not be discovered after the run.
    check_output_paths(
        queries=args.queries,
        config=args.config,
        json_out=args.json_out,
        answerable_json=args.answerable_json if args.answerable else None,
        # The gold answers are an input even on a retrieval-only run: the
        # default path is checked in, and --json must not overwrite it.
        answers=args.answers,
        cache_dir=cache_dir,
        prompts=(str(ANSWERER_PROMPT_PATH), str(JUDGE_PROMPT_PATH)),
        readonly=args.judge_cache_readonly,
        force=args.force,
        force_json=args.force_json,
    )

    config_path = os.path.expanduser(args.config)
    config = GuaipecaConfig.from_yaml(config_path)
    if args.budget_chars is not None:
        budget_chars = args.budget_chars
        budget_origin = "flag"
    else:
        budget_chars = config.search.max_chars
        budget_origin = "config"

    model_name = config.embedding.model
    dimensions = config.embedding.dimensions

    if args.model:
        model_name = args.model
        if args.dimensions:
            dimensions = args.dimensions
        config.embedding.model = model_name
        config.embedding.dimensions = dimensions
        slug = model_name.replace("/", "-")
        original_data_dir = Path(config.indexing.data_dir)
        config.indexing.data_dir = str(original_data_dir / "eval" / slug)

    converter = Converter(cache_dir=str(Path(config.indexing.data_dir) / "converted"))
    embedder = EmbeddingService(
        model_name=config.embedding.model,
        cache_dir=config.embedding.cache_dir,
        dimensions=config.embedding.dimensions,
        preprocess=config.embedding.preprocess,
        cache_ttl_seconds=config.embedding.cache_ttl_seconds,
        cache_max_entries=config.embedding.cache_max_entries,
    )
    # Force the first embed so a model whose real width differs from config is
    # corrected before any FAISS index is sized. Without this, a 768d model
    # over a 384d config asserts inside index.add().
    embedder.embed_query("warmup")
    if isinstance(getattr(embedder, "dimensions", None), int):
        config.embedding.dimensions = embedder.dimensions
        dimensions = embedder.dimensions
    searcher = Searcher(config=config, embedding_service=embedder, converter=converter)
    _preflight_dimensions(searcher)

    if args.calibrate:
        if not args.on_topic and not args.off_topic:
            raise SystemExit(
                "error: --calibrate needs at least one --on-topic or --off-topic query"
            )
        print(f"Config: {config_path}")
        report = calibrate(searcher, args.on_topic, args.off_topic)
        print_calibration(report)
        if args.json_out:
            _write_json(args.json_out, report)
            print(f"Wrote JSON: {args.json_out}")
        return 0

    # Parse modes first: which index components are required depends on them.
    mode_specs: list[str] = []
    for m in args.modes.split(","):
        m = m.strip().lower()
        if m not in {"dense", "bm25", "hybrid"}:
            raise SystemExit(f"error: unknown mode {m!r} (use dense,bm25,hybrid)")
        if m not in mode_specs:
            mode_specs.append(m)
    wants_dense = any(m in {"dense", "hybrid"} for m in mode_specs)
    wants_bm25 = any(m in {"bm25", "hybrid"} for m in mode_specs)

    # --domains is parsed exactly like --modes: comma-separated, stripped and
    # de-duplicated. An empty value is refused rather than read as "no scope":
    # an empty scope selects nothing (#269, T4/T5).
    flag_domains: list[str] | None = None
    if args.domains is not None:
        flag_domains = []
        for value in args.domains.split(","):
            value = value.strip()
            if not value:
                raise SystemExit(
                    "error: --domains values must be non-empty domain ids"
                )
            if value not in flag_domains:
                flag_domains.append(value)
        if not flag_domains:
            raise SystemExit(
                "error: --domains needs at least one domain id"
            )

    # A scope may be requested by the flag or by a golden row's own `domains:`
    # field. bm25 has no scope parameters and a post-filtered result is a
    # different operation, so refuse before the index-build loop. This is not
    # free: the refusal sits after GuaipecaConfig.from_yaml, the Converter, the
    # embedder warm-up, Searcher(...) and _preflight_dimensions(), which opens
    # every corpus's existing index (that is how dimensions are checked). A
    # refused run therefore pays config load and warm-up (~0.6 s here) but
    # never the corpus build, and writes no --json file (#269, T5 §3.3, P9).
    # The plan (#287 arm 3) is read and validated here, before any index work:
    # a plan that disagrees with the questions must not cost a build.
    scope_plan = None
    if args.scope_plan is not None:
        if args.domains is not None:
            raise SystemExit(
                "error: --scope-plan and --domains name two different scopes; "
                "pass one of them"
            )
        scope_plan = load_scope_plan(args.scope_plan, queries)
        row_scopes = any(q.get("domains") for q in queries or [])
        if row_scopes:
            raise SystemExit(
                "error: --scope-plan and a golden row's own 'domains:' name two "
                "different scopes; the arm's fixture must carry no domains:"
            )

    row_scope_requested = any(q.get("domains") for q in queries or [])
    scope_requested = (
        flag_domains is not None or row_scope_requested or scope_plan is not None
    )
    if scope_requested and "bm25" in mode_specs:
        raise SystemExit(
            f"error: {'--scope-plan' if scope_plan is not None else '--domains'} "
            "cannot scope the bm25 mode: Searcher.search_bm25 "
            "takes no scope parameters, and filtering its results after the "
            "cutoff is not the scoped-search operation (narrowing happens "
            "before ranking). Drop bm25: --modes hybrid   or   --modes "
            "dense,hybrid"
        )
    if args.answerable and scope_requested:
        raise SystemExit(
            "error: --answerable is not supported with a domain scope in this "
            "change; run the retrieval arm and the answerable pass separately"
        )

    # Build any missing index component before evaluating. Refuse to touch a
    # corpus whose path is gone: force=True would overwrite a populated index
    # with an empty one.
    for name, corpus_idx in searcher.corpora.items():
        with corpus_idx._rwlock.read_lock():
            corpus_idx._load()
            has_dense = (
                corpus_idx._faiss_index is not None
                and corpus_idx._faiss_index.ntotal > 0
            )
            has_bm25 = corpus_idx.has_bm25_index
        needs_index = (wants_dense and not has_dense) or (wants_bm25 and not has_bm25)
        if not (needs_index or args.reindex):
            continue
        corpus_path = Path(corpus_idx.corpus.path).expanduser()
        if not corpus_path.is_dir():
            raise SystemExit(
                f"error: corpus '{name}' path does not exist or is not a directory: "
                f"{corpus_path}; refusing to index"
            )
        print(f"Indexing corpus '{name}' ...")
        stats = searcher.index_corpus(corpus_name=name, force=args.reindex)
        error = stats.get("error") if isinstance(stats, dict) else None
        if error:
            raise SystemExit(f"error: indexing corpus '{name}' failed: {error}")
        if (
            isinstance(stats, dict)
            and stats.get("files_indexed", 0) == 0
            and stats.get("files_skipped", 0) == 0
        ):
            raise SystemExit(
                f"error: corpus '{name}' produced no files from {corpus_path}; "
                "refusing to score an empty index"
            )

    # Verify every requested mode actually has the component it needs.
    for name, corpus_idx in searcher.corpora.items():
        with corpus_idx._rwlock.read_lock():
            corpus_idx._load()
            dense_ok = (
                corpus_idx._faiss_index is not None
                and corpus_idx._faiss_index.ntotal > 0
            )
            bm25_ok = corpus_idx.has_bm25_index
        if wants_dense and not dense_ok:
            raise SystemExit(
                f"error: corpus '{name}' has no dense index; re-run with --reindex"
            )
        if wants_bm25 and not bm25_ok:
            raise SystemExit(
                f"error: corpus '{name}' has no BM25 index; install bm25s "
                "and re-run with --reindex"
            )

    _preflight_dimensions(searcher)

    # #297: the assignment this generation stores, read once after the index
    # work (so a --reindex build is the one compared) and before scoring (so
    # the G4 gate and the payload read the same value).
    applied = _applied_scope(searcher, config_path) if scope_requested else None
    scored_corpora = (
        _scope_applying_corpora(searcher, queries, flag_domains, scope_plan)
        if scope_requested
        else set()
    )

    scored = [q for q in queries if q["expect"]]
    if not scored:
        print(
            "warning: no query has an 'expect' list — nothing can be scored. "
            "Add expected source filenames to score recall.",
            file=sys.stderr,
        )

    print(f"Loaded {len(queries)} queries ({len(scored)} scored) from {args.queries}")
    print(f"Config: {config_path}")
    if args.model:
        print(f"Model: {model_name} ({dimensions}d)")

    if args.toc_rerank:
        # Only dense and hybrid get toc_rerank variants; bm25 is unaffected.
        toc_modes = []
        for m in mode_specs:
            toc_modes.append(m)
            if m in {"dense", "hybrid"}:
                toc_modes.append(f"{m}+toc")
        # dedupe while preserving order
        seen = set()
        mode_specs = [m for m in toc_modes if not (m in seen or seen.add(m))]

    reports = []
    cutoffs = tuple(args.cutoffs)
    for mode in mode_specs:
        toc = mode.endswith("+toc")
        base_mode = mode.replace("+toc", "")
        rep = evaluate_mode(
            searcher,
            queries,
            mode=base_mode,
            toc_rerank=toc,
            cutoffs=cutoffs,
            budget=budget_chars,
            record_results=args.record_results,
            flag_domains=flag_domains,
            scope_plan=scope_plan,
        )
        rep["mode"] = mode  # preserve the +toc suffix in the report
        reports.append(rep)

    answerable_payload = None
    answerable_print = None
    if args.answerable:
        answerable_top_k = args.answerable_top_k
        mode_results = {}
        for mode in mode_specs:
            toc = mode.endswith("+toc")
            base_mode = mode.replace("+toc", "")
            print(f"Answerable pass: {mode} ...", flush=True)
            mode_results[mode] = answerable_mode(
                searcher,
                queries,
                mode=base_mode,
                toc_rerank=toc,
                answerable_top_k=answerable_top_k,
                budget=budget_chars,
                answers=answers,
                answerer_cmd=args.answerer_cmd,
                answerer_id=args.answerer_id,
                answerer_prompt=answerer_prompt,
                judge_cmd=args.judge_cmd,
                judge_id=args.judge_id,
                judge_prompt=judge_prompt,
                cache_dir=cache_dir,
                readonly=args.judge_cache_readonly,
                cmd_timeout=args.cmd_timeout,
                label=mode,
            )
        answerable_payload = ea.build_answerable_payload(
            mode_results,
            answerer_id=args.answerer_id,
            judge_id=args.judge_id,
            answerer_prompt=answerer_prompt,
            judge_prompt=judge_prompt,
            answerer_prompt_path=str(ANSWERER_PROMPT_PATH),
            judge_prompt_path=str(JUDGE_PROMPT_PATH),
            answers_path=args.answers,
            answers_sha256=answers_sha256,
            golden_set=args.queries,
            golden_set_sha256=golden_set_sha256,
            config_path=config_path,
            model_name=model_name,
            dimensions=dimensions,
            cutoffs=list(cutoffs),
            answerable_top_k=answerable_top_k,
            budget=budget_chars,
            budget_origin=budget_origin,
            cache_dir=cache_dir,
            cmd_timeout=int(args.cmd_timeout),
            queries_count=len(queries),
            ambiguous=ea.ambiguous_gold(answers),
        )
        answerable_print = {
            report["mode"]: report for report in answerable_payload["reports"]
        }
        print(
            f"answerable: {args.answerer_id} -> {args.judge_id}  "
            f"(pipeline metric; report schema {ea.REPORT_SCHEMA})"
        )
        excluded = answerable_payload["headline"]["excluded"]
        if excluded:
            print(
                "answerable: headline (n="
                f"{answerable_payload['headline']['n']}) excludes "
                "ambiguous gold: "
                + ", ".join(f"{item['query']!r}" for item in excluded)
            )

    # G3 (#269, T8): print the partition histogram before the headline and
    # refuse the all-rows-one-document lookup. The gate runs here, not in a
    # consumer of --json, because this is where a headline number is printed:
    # a partition that would measure a lookup never reaches the table.
    if scope_requested:
        gate = partition_gate(searcher, queries, flag_domains, scope_plan)
        if gate is None:
            # #297: a run that actually narrows a row to a scope, on a
            # generation that cannot count what the scope keeps, cannot
            # evidence its claim. Refuse instead of publishing at exit 0. A
            # run whose every row abstains applies no scope (the plan ran it
            # unscoped, which the payload records), so it keeps the old
            # warning: there is no scope claim for a missing inventory to
            # falsify.
            if _scoped_row_count(queries, flag_domains, scope_plan):
                print(
                    "error: G3 refuses this run: a scope was requested, but "
                    "the searcher holds no stored document records (the "
                    "generation's document_records.json is missing or "
                    "empty), so the scope cannot be evidenced: the run "
                    "cannot count the documents it keeps. Re-run with "
                    "--reindex to rebuild the generation, or drop the scope.",
                    file=sys.stderr,
                )
                return 1
            print(
                "G3 partition gate: not evaluated — the searcher holds no "
                "stored document records",
                file=sys.stderr,
            )
        else:
            print(format_partition_gate(gate))
            if gate["scoped_rows"] != gate["scored_rows"]:
                print(
                    f"warning: G3 is not applicable to the unscoped "
                    f"{gate['scored_rows'] - gate['scoped_rows']} of "
                    f"{gate['scored_rows']} scored rows: it judges only the "
                    "rows that apply a scope",
                    file=sys.stderr,
                )
            if gate["fires"]:
                print(
                    f"error: G3 refuses this run: all {gate['scored_rows']} "
                    "scored rows keep exactly one in-scope document. That is "
                    "the target leg's tautology at document grain: the scoped "
                    "search narrows to the expected file itself, so the number "
                    "measures a lookup, not a filter. G3 sees only the "
                    "all-rows-one case (and, separately, a row that keeps no "
                    "document); every other partition passes it and must be "
                    "judged from the published histogram.",
                    file=sys.stderr,
                )
                return 1
            if gate["mean"] == 0.0 and gate["scoped_rows"]:
                # guaipeca#292: a scope that keeps zero documents in every row
                # has measured nothing — the partition is empty, and every
                # metric below reads 0.000 for that reason, not for a retrieval
                # result. Refused here, before the report and before the payload
                # is written: the run that produces it is a failed build of the
                # taxonomy or the override (a key form the index never stored),
                # and a number it can be quoted from is worse than no number.
                # guaipeca#297 F3: the refusal is about a scope that keeps
                # nothing, so it must not fire on a run whose every row
                # abstains — that run applies no scope (``scoped_rows == 0``)
                # and has no scope claim to falsify, whether or not the
                # generation holds records.
                print(
                    "error: G3 refuses this run: the scope keeps 0 documents "
                    f"in all {gate['scoped_rows']} scoped row(s) (mean 0.00). "
                    "A scope that selects nothing measures nothing: this is a "
                    "failed partition or an override keyed in a form the index "
                    "did not store, not a retrieval result. No report or JSON "
                    "is written.",
                    file=sys.stderr,
                )
                return 1
            dead = [
                row for row in gate["rows"] if row["documents"] == 0
            ]
            if dead:
                # #297 T5: a dead row among live ones has mean > 0 and
                # fires False, so before this branch it published silently.
                # The guard tests == 0, never truthiness: an unscoped row
                # carries documents None and must not be read as dead.
                named = "; ".join(
                    f"{row['query']!r} scoped to "
                    + ", ".join(row["scope"])
                    for row in dead[:3]
                )
                more = (
                    f"; and {len(dead) - 3} more"
                    if len(dead) > 3
                    else ""
                )
                print(
                    f"error: G3 refuses this run: {len(dead)} of "
                    f"{gate['scored_rows']} scored row(s) keep 0 in-scope "
                    f"documents ({named}{more}). A row whose scope keeps no "
                    "document has measured nothing; its 0.000 is the empty "
                    "partition, not a retrieval result. No report or JSON "
                    "is written.",
                    file=sys.stderr,
                )
                return 1
            if gate["scoped_rows"] and gate["mean"] < PARTITION_MEAN_FLOOR:
                print(
                    f"warning: G3 flags this partition: mean in-scope "
                    f"documents per row {gate['mean']:.2f} is below "
                    f"{PARTITION_MEAN_FLOOR:.1f}; the number is published, "
                    "not refused",
                    file=sys.stderr,
                )

        # G4 (#297, T3): the numbers were scored from the generation's stored
        # assignment, and the payload names the override file on disk. Those
        # are the same only while the two agree; when they do not, the run
        # would publish a false provenance, so it refuses here — after the
        # G3 count branches, whose messages are the more specific diagnosis
        # when both apply, and before the table and the JSON.
        for note in _applied_scope_notes(applied, scored_corpora):
            print(note, file=sys.stderr)
        refusal = (
            _applied_scope_refusal(applied, scored_corpora)
            if applied is not None
            else None
        )
        if refusal is not None:
            print(refusal, file=sys.stderr)
            return 1

    print_report(
        reports,
        scored_total=len(scored),
        model_name=model_name,
        dimensions=dimensions,
        config_path=config_path,
        budget=budget_chars,
        answerable=answerable_print,
    )
    if answerable_print is not None:
        print(
            "Ans = answerable_rate over all scored queries (delivered context "
            "-> answerer -> judge); the report's headline drops flagged "
            "ambiguous gold. See benchmarks/README.md."
        )

    if args.verbose:
        print_per_query(reports)

    print_must_not_violations(reports)

    if args.json_out:
        corpora_info = []
        for name, corpus_idx in searcher.corpora.items():
            corpus_idx._load()
            corpora_info.append({
                "name": name,
                "path": corpus_idx.corpus.path,
                "weight": corpus_idx.corpus.weight,
                "chunks": len(corpus_idx._chunks),
                "vectors": corpus_idx._faiss_index.ntotal if corpus_idx._faiss_index else 0,
                "bm25_available": corpus_idx._bm25_retriever is not None,
            })
        # 1.4 names the per-result evidence record (#275); 1.5 names the scoped
        # provenance block (#269); 1.6 names the must_not record (#290); 1.7
        # adds the applied-override membership block (#297). Each is claimed
        # only when its content exists, so a flag-off run stays byte-identical
        # and every existing 1.3 pin holds. A set with no `must_not` row emits
        # neither the row key nor the mode key. The scoped rung sits above the
        # must_not rung because the ladder is elif-ordered: a scoped run that
        # also carries must_not carries both records and must claim the newer
        # version, not under-claim 1.6.
        recorded = any(
            bool(pq.get("results"))
            for rep in reports
            for pq in rep.get("per_query", [])
        )
        must_not_reported = any(
            "must_not_violations" in rep for rep in reports
        )
        provenance = (
            _scope_provenance(
                searcher,
                config_path=config_path,
                queries_path=args.queries,
                queries=queries,
                effective_modes=sorted(
                    {report["mode"].replace("+toc", "") for report in reports}
                ),
                scope_plan=scope_plan,
                applied=applied,
                scored_corpora=scored_corpora,
            )
            if scope_requested
            else None
        )
        if provenance is not None:
            schema_version = "1.7"
        elif must_not_reported:
            schema_version = "1.6"
        elif args.record_results and recorded:
            schema_version = "1.4"
        else:
            schema_version = "1.3"
        out = {
            "schema_version": schema_version,
            "generated_at": datetime.now(UTC).isoformat(),
            "golden_set": args.queries,
            "config": config_path,
            "model": model_name,
            "dimensions": dimensions,
            "cutoffs": list(cutoffs),
            "budget": {
                "unit": BUDGET_UNIT,
                "value": budget_chars,
                "origin": budget_origin,
                "return_mode": BUDGET_RETURN_MODE,
                "evidence": BUDGET_EVIDENCE,
                "rule": BUDGET_RULE,
            },
            "scored_queries": len(scored),
            "corpora": corpora_info,
            **({"provenance": provenance} if provenance is not None else {}),
            "reports": reports,
        }
        if args.scrub_paths:
            out = scrub_scope_paths(out)
        _write_json(args.json_out, out)
        print(f"\nWrote JSON: {args.json_out}")

    if answerable_payload is not None:
        if args.judge_cache_readonly:
            print(
                "\n--judge-cache-readonly: not writing the answerable JSON "
                f"({args.answerable_json}); a readonly replay writes no report"
            )
        else:
            ea.require_public_report_paths(
                answerable_payload, destination=args.answerable_json
            )
            _write_json(args.answerable_json, answerable_payload)
            print(f"\nWrote answerable JSON: {args.answerable_json}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
