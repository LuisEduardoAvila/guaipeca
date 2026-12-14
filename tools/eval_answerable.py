#!/usr/bin/env python3
"""Answerable-rate harness for Guaipeca (part of #123).

This module is the instrument, not a recorded result. It answers one question:

    given the context a retrieval pipeline actually delivers, can an answerer
    answer the golden query correctly, as judged against a reviewed gold answer?

It deliberately does **not** import ``eval_retrieval``. ``eval_retrieval`` is a
``__main__`` script, and importing it from here would either double-import it or
create a cycle once the CLI wires this module in. The CLI imports this module;
this module imports only the standard library (plus PyYAML, lazily, for the two
data files).

Pipeline and protocol
----------------------
Both stages are external commands:

* **answer** receives ``query`` plus the delivered ``context`` chunks and returns
  ``{"answer": "..."}``.
* **judge** receives ``query``, the gold ``answer``/``key_points``, the
  answerer's ``answer`` and the same ``context``, and returns a structured
  verdict.

One JSON object goes in on stdin, one comes out on stdout. The prompt text is
sent in every request, so the recorded prompt hash is verifiably the prompt the
command saw. Malformed output is a hard error: it is never laundered into
``answerable=false``.

Delivery set
------------
The delivered context is a rank-order **prefix** of the retrieval results. A
result is charged its full ``get_chunk(chunk_id)["text"]`` length, the same unit
used by ``recall@budget`` (#122). The walk stops at the first result that would
exceed the budget or whose text is missing/empty; it never skips ahead to a
later smaller chunk. That keeps the delivered set a prefix, and makes
``delivered_chars <= budget`` true by construction.

Cache
-----
One JSON file per ``<cache_dir>/<stage>/<key>.json``. The key is the sha256 of a
canonical object covering the canonical request, the stage, the configured
stage id and the prompt hash. Writes are atomic (``tmp`` + ``os.replace``). A
cache hit is re-validated before reuse, so a corrupt or substituted entry is a
hard error rather than a silent score change. The judge entry also carries the
walk's ``delivery`` block (delivered context, chunk ids, characters, stop), so
a replay can recompute the delivery record instead of trusting the report.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import NoReturn

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

PROTOCOL = "guaipeca-answerable/1"
CACHE_PROTOCOL = "guaipeca-answerable-cache/2"
REPORT_SCHEMA = "answerable/1"
ANSWERS_SCHEMA = "answerable-answers/1"

STAGE_ANSWER = "answer"
STAGE_JUDGE = "judge"
STAGES = (STAGE_ANSWER, STAGE_JUDGE)

DELIVERY_UNIT = "chars"
DELIVERY_EVIDENCE = "chunk_text"
DELIVERY_RETURN_MODE = "chunks"
DELIVERY_RULE = (
    "walk results in rank order; include a result iff cumulative_chars + "
    "len(get_chunk(chunk_id)['text']) <= budget; stop at the first result that "
    "would exceed the budget or whose text is missing or empty; the delivered "
    "set is a prefix, never a skip; delivered_chars is the sum of included "
    "chunk text"
)

MEASURES = (
    "end-to-end pipeline (delivered context -> answerer -> judge); not a pure "
    "retriever metric and not comparable one-to-one with recall@k"
)

HEADLINE_RULE = (
    "pooled answerable_rate, context_sufficient_rate, by_kind and macro are "
    "computed over every golden query whose gold answer is not flagged "
    "'ambiguous' in answers.yaml; each flagged query's recorded verdict is "
    "listed in the mode's 'excluded' records and never enters the headline; "
    "each mode's 'n' and by-kind counts still cover every golden query"
)

DEFAULT_CMD_TIMEOUT = 300

ANSWER_REQUEST_KEYS = frozenset(
    {"protocol", "stage", "prompt", "query", "context"}
)
JUDGE_REQUEST_KEYS = frozenset(
    {"protocol", "stage", "prompt", "query", "gold", "answer", "context"}
)
CONTEXT_ITEM_KEYS = frozenset({"ordinal", "text"})

_REPO_ROOT = Path(__file__).resolve().parent.parent

# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _fail(message: str) -> NoReturn:
    """Abort the whole run with one named error line."""
    raise SystemExit(f"error: {message}")


def canonical_path(path: str | os.PathLike[str]) -> Path:
    """One canonical form for every CLI path: ``~`` expanded, then resolved.

    The guard, the writer and the recorder must agree exactly. A path that is
    spelled differently in two places (a literal ``~``, a cwd-relative
    ``fixture/answers.yaml``) can otherwise pass one check and be used
    elsewhere, which is how a report records a path replay cannot find or the
    sanitiser never inspects.
    """
    return Path(os.path.expanduser(path)).resolve()


def display_path(path: str | os.PathLike[str]) -> str:
    """Return a repository-relative path when possible.

    A checked-in report must not carry a machine path. The path is canonicalised
    first (``~`` expanded, resolved against the caller's cwd), so a relative
    input is recorded as the file that was actually read: replay resolves the
    recorded value against the repository root, and a bare cwd-relative string
    would name a different file there. Paths under this repository become
    relative; everything else is left absolute (a caller that points at ``/tmp``
    during a test gets the absolute path, as it should).
    """
    p = canonical_path(path)
    try:
        return p.relative_to(_REPO_ROOT).as_posix()
    except ValueError:
        return p.as_posix()


def canonical_json(obj) -> bytes:
    """Canonical UTF-8 JSON: sorted keys, no whitespace, non-ASCII preserved."""
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def sha256_text(text: str) -> str:
    """Hex sha256 of the UTF-8 bytes of ``text``."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def request_sha256(request: dict) -> str:
    """Hex sha256 of the canonical request object."""
    return hashlib.sha256(canonical_json(request)).hexdigest()


def context_sha256(context: list[dict]) -> str:
    """Hex sha256 of the canonical ``[{ordinal, text}]`` context array."""
    return hashlib.sha256(canonical_json(context)).hexdigest()


def gold_sha256(gold: dict) -> str:
    """Hex sha256 of the canonical ``{answer, key_points}`` gold object."""
    return hashlib.sha256(
        canonical_json(
            {"answer": gold["answer"], "key_points": list(gold["key_points"])}
        )
    ).hexdigest()


# ---------------------------------------------------------------------------
# Gold answers (schema answerable-answers/1)
# ---------------------------------------------------------------------------

_ANSWER_REQUIRED_KEYS = frozenset({"query", "answer", "key_points", "evidence"})
_ANSWER_OPTIONAL_KEYS = frozenset({"ambiguous"})
_ANSWER_KEYS = _ANSWER_REQUIRED_KEYS | _ANSWER_OPTIONAL_KEYS
_ANSWERS_TOP_KEYS = frozenset({"schema", "answers"})


def _single_line(value, where: str) -> str:
    if not isinstance(value, str):
        _fail(f"{where} must be a string")
    if "\n" in value or "\r" in value:
        _fail(f"{where} must be a single line")
    stripped = value.strip()
    if not stripped:
        _fail(f"{where} must not be empty")
    return stripped


def _parse_evidence(value, where: str) -> str:
    if not isinstance(value, str):
        _fail(f"{where} must be a string of the form <file>:<line-or-page>")
    text = value.strip()
    file_part, sep, num_part = text.rpartition(":")
    if not sep or not file_part or not num_part.isdigit():
        _fail(
            f"{where} must be '<corpus-relative file>:<positive integer>', "
            f"got {value!r}"
        )
    if int(num_part) < 1:
        _fail(f"{where} line/page must be >= 1, got {value!r}")
    return text


def load_answers(path: str | os.PathLike[str]) -> dict[str, dict]:
    """Load and strictly validate ``answers.yaml``.

    Returns a mapping keyed by the exact (stripped) query string. The schema is
    deliberately strict unlike ``load_golden_set``: an unknown key, a duplicate
    query, a short key-point list or a malformed evidence entry is a hard error,
    because a recorded rate is only meaningful over exactly the reviewed set.

    One optional key, ``ambiguous``, carries a one-line note explaining why a
    gold answer has more than one defensible reading. A flagged query is still
    judged and its verdict is still recorded per query, but it is kept out of
    the pooled headline (see ``HEADLINE_RULE``) so the headline does not depend
    on which reading the judge happened to take. The flag lives in the reviewed,
    hashed answers file rather than in the report, so an operator cannot
    retroactively exclude a failing query.
    """
    p = canonical_path(path)
    if not p.is_file():
        _fail(f"answers file not found: {display_path(p)}")
    text = p.read_text(encoding="utf-8")
    try:
        import yaml  # type: ignore
    except ImportError:
        _fail("PyYAML not installed; the answers file must be YAML")
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        _fail(f"answers file {display_path(p)} is not valid YAML: {exc}")

    if not isinstance(data, dict):
        _fail(f"{display_path(p)}: top level must be a mapping")
    if set(data) != _ANSWERS_TOP_KEYS:
        unexpected = sorted(set(data) - _ANSWERS_TOP_KEYS)
        missing = sorted(_ANSWERS_TOP_KEYS - set(data))
        _fail(
            f"{display_path(p)}: top level keys must be exactly "
            f"{sorted(_ANSWERS_TOP_KEYS)}; unexpected={unexpected} missing={missing}"
        )
    if data["schema"] != ANSWERS_SCHEMA:
        _fail(
            f"{display_path(p)}: schema must be {ANSWERS_SCHEMA!r}, "
            f"got {data['schema']!r}"
        )

    raw_answers = data["answers"]
    if not isinstance(raw_answers, list) or not raw_answers:
        _fail(f"{display_path(p)}: 'answers' must be a non-empty list")

    answers: dict[str, dict] = {}
    for i, raw in enumerate(raw_answers):
        where = f"{display_path(p)}: answers[{i}]"
        if not isinstance(raw, dict):
            _fail(f"{where} must be a mapping")
        unexpected = sorted(set(raw) - _ANSWER_KEYS)
        missing = sorted(_ANSWER_REQUIRED_KEYS - set(raw))
        if unexpected or missing:
            _fail(
                f"{where} keys must be exactly "
                f"{sorted(_ANSWER_REQUIRED_KEYS)} plus optional "
                f"{sorted(_ANSWER_OPTIONAL_KEYS)}; "
                f"unexpected={unexpected} missing={missing}"
            )

        query = _single_line(raw["query"], f"{where}.query")
        if query in answers:
            _fail(f"{where}.query duplicates an earlier answer: {query!r}")

        answer = _single_line(raw["answer"], f"{where}.answer")

        key_points_raw = raw["key_points"]
        if not isinstance(key_points_raw, list):
            _fail(f"{where}.key_points must be a list")
        if not 1 <= len(key_points_raw) <= 5:
            _fail(
                f"{where}.key_points must contain 1-5 entries, "
                f"got {len(key_points_raw)}"
            )
        key_points = [
            _single_line(point, f"{where}.key_points[{j}]")
            for j, point in enumerate(key_points_raw)
        ]

        evidence_raw = raw["evidence"]
        if not isinstance(evidence_raw, list):
            _fail(f"{where}.evidence must be a list")
        if not 1 <= len(evidence_raw) <= 5:
            _fail(
                f"{where}.evidence must contain 1-5 entries, "
                f"got {len(evidence_raw)}"
            )
        evidence = [
            _parse_evidence(item, f"{where}.evidence[{j}]")
            for j, item in enumerate(evidence_raw)
        ]

        answers[query] = {
            "query": query,
            "answer": answer,
            "key_points": key_points,
            "evidence": evidence,
            "ambiguous": (
                _single_line(raw["ambiguous"], f"{where}.ambiguous")
                if "ambiguous" in raw
                else None
            ),
        }

    return answers


def ambiguous_gold(answers: dict[str, dict]) -> dict[str, str]:
    """The queries whose gold answer is flagged ``ambiguous``, with the note."""
    return {
        query: entry["ambiguous"]
        for query, entry in answers.items()
        if entry.get("ambiguous")
    }


def check_answers_cover_golden(
    answers: dict[str, dict],
    queries: list[dict],
    path: str | os.PathLike[str],
) -> None:
    """Require exact set equality between gold answers and golden queries."""
    golden = [str(q["query"]).strip() for q in queries]
    golden_set = set(golden)
    for query in golden:
        if query not in answers:
            _fail(
                f"query {query!r} has no gold answer in {display_path(path)}"
            )
    for query in answers:
        if query not in golden_set:
            _fail(
                f"answer for query {query!r} is not in the golden set "
                f"(answers file {display_path(path)})"
            )


# ---------------------------------------------------------------------------
# Delivery walk
# ---------------------------------------------------------------------------


def _validate_budget(budget: int) -> None:
    if isinstance(budget, bool) or not isinstance(budget, int):
        raise ValueError(f"budget must be an int >= 1, got {budget!r}")
    if budget < 1:
        raise ValueError(f"budget must be >= 1, got {budget}")


def deliver_context(searcher, results: list[dict], budget: int) -> dict:
    """Build the rank-order prefix context for one query.

    Returns::

        {
          "context": [{"ordinal": 1, "text": "..."}],
          "chunk_ids": ["...", ...],
          "delivered_chars": 812,
          "stop": {"ordinal": 3, "reason": "budget"|"missing"|"end"},
          "missing_chunk": None | "<chunk id>",
        }

    ``ordinal`` is the 1-based rank. The walk stops (never skips) at the first
    result that would exceed the budget or whose chunk text is absent or empty.
    A genuinely absent or empty chunk is a ``missing`` stop. A raising
    ``get_chunk`` is an infrastructure failure, not missing evidence: it aborts
    the run with a named error so a broken lookup cannot be recorded as a
    legitimate miss. (The retrieval budget path keeps its own documented
    miss semantics in ``result_char_sizes``.)
    """
    _validate_budget(budget)

    context: list[dict] = []
    chunk_ids: list[str] = []
    delivered = 0
    stop: dict = {"ordinal": None, "reason": "end"}
    missing_chunk: str | None = None

    for ordinal, result in enumerate(results, start=1):
        chunk_id = result.get("chunk_id") if isinstance(result, dict) else None
        if not chunk_id:
            missing_chunk = "<no chunk_id>"
            stop = {"ordinal": ordinal, "reason": "missing"}
            break

        chunk = None
        try:
            chunk = searcher.get_chunk(chunk_id)
        except Exception as exc:
            _fail(
                f"get_chunk({chunk_id!r}) failed while building the "
                f"answerable context: {exc}"
            )
        text = chunk.get("text") if isinstance(chunk, dict) else None
        if not isinstance(text, str) or not text:
            missing_chunk = str(chunk_id)
            stop = {"ordinal": ordinal, "reason": "missing"}
            break

        if delivered + len(text) > budget:
            stop = {"ordinal": ordinal, "reason": "budget"}
            break

        context.append({"ordinal": ordinal, "text": text})
        chunk_ids.append(str(chunk_id))
        delivered += len(text)

    return {
        "context": context,
        "chunk_ids": chunk_ids,
        "delivered_chars": delivered,
        "stop": stop,
        "missing_chunk": missing_chunk,
    }


DELIVERY_KEYS = frozenset(
    {"context", "chunk_ids", "delivered_chars", "stop", "missing_chunk"}
)


def normalize_delivery(delivery, where: str) -> dict:
    """Validate and normalise a recorded delivery block.

    The block is the walk's own output (``deliver_context``). Storing it next
    to a cached stage response is what lets replay recompute ``context_sha256``
    and ``delivered_chars`` from the entry instead of trusting the report: a
    shortened ``chunk_ids``, a zeroed hash or a fabricated ``stop`` then has to
    contradict the cache entry, not only the report.

    Raises ``ValueError`` naming ``where``; callers turn that into ``_fail``.
    """
    if not isinstance(delivery, dict):
        raise ValueError(f"{where}: delivery must be an object")
    unexpected = sorted(set(delivery) - DELIVERY_KEYS)
    missing = sorted(DELIVERY_KEYS - set(delivery))
    if unexpected or missing:
        raise ValueError(
            f"{where}: delivery keys must be exactly "
            f"{sorted(DELIVERY_KEYS)}; unexpected={unexpected} "
            f"missing={missing}"
        )

    try:
        context = _clean_context(delivery["context"])
    except ValueError as exc:
        raise ValueError(f"{where}: {exc}") from None
    for item in context:
        if not item["text"]:
            raise ValueError(
                f"{where}: delivery context ordinal {item['ordinal']} is empty"
            )
    ordinals = [item["ordinal"] for item in context]
    expected_ordinals = list(range(1, len(context) + 1))
    if ordinals != expected_ordinals:
        raise ValueError(
            f"{where}: delivery context ordinals must be 1..{len(context)} "
            "in order"
        )

    chunk_ids = delivery["chunk_ids"]
    if not isinstance(chunk_ids, list) or not all(
        isinstance(chunk_id, str) and chunk_id for chunk_id in chunk_ids
    ):
        raise ValueError(
            f"{where}: delivery chunk_ids must be a list of non-empty strings"
        )
    if len(set(chunk_ids)) != len(chunk_ids):
        raise ValueError(f"{where}: delivery chunk_ids repeat an id")
    if len(chunk_ids) != len(context):
        raise ValueError(
            f"{where}: delivery records {len(chunk_ids)} chunk id(s) for "
            f"{len(context)} delivered chunk(s)"
        )

    delivered = sum(len(item["text"]) for item in context)
    if delivery["delivered_chars"] != delivered:
        raise ValueError(
            f"{where}: delivery delivered_chars {delivery['delivered_chars']!r} "
            f"does not equal the delivered text length {delivered}"
        )

    stop = delivery["stop"]
    if not isinstance(stop, dict) or set(stop) != {"ordinal", "reason"}:
        raise ValueError(
            f"{where}: delivery stop must be exactly {{'ordinal', 'reason'}}"
        )
    reason = stop["reason"]
    if reason not in ("budget", "missing", "end"):
        raise ValueError(
            f"{where}: delivery stop reason must be 'budget', 'missing' or "
            f"'end', got {reason!r}"
        )
    if reason == "end":
        if stop["ordinal"] is not None:
            raise ValueError(
                f"{where}: an 'end' stop consumed every result and must "
                f"record ordinal null, got {stop['ordinal']!r}"
            )
    elif stop["ordinal"] != len(context) + 1:
        raise ValueError(
            f"{where}: a {reason!r} stop excludes the result right after the "
            f"prefix, so its ordinal must be {len(context) + 1}, got "
            f"{stop['ordinal']!r}"
        )

    missing_chunk = delivery["missing_chunk"]
    if reason == "missing":
        if not isinstance(missing_chunk, str) or not missing_chunk:
            raise ValueError(
                f"{where}: a 'missing' stop must name its missing_chunk"
            )
        if missing_chunk in chunk_ids:
            raise ValueError(
                f"{where}: missing_chunk {missing_chunk!r} is also recorded as "
                "delivered"
            )
    elif missing_chunk is not None:
        raise ValueError(
            f"{where}: missing_chunk is set but the stop reason is {reason!r}"
        )

    return {
        "context": context,
        "chunk_ids": list(chunk_ids),
        "delivered_chars": delivered,
        "stop": {"ordinal": stop["ordinal"], "reason": reason},
        "missing_chunk": missing_chunk,
    }


# ---------------------------------------------------------------------------
# Request builders
# ---------------------------------------------------------------------------


def _clean_context(context: list[dict]) -> list[dict]:
    """Keep only ``ordinal`` and ``text``; never forward source metadata."""
    clean = []
    for i, item in enumerate(context, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"context[{i - 1}] must be a mapping")
        if "ordinal" not in item or "text" not in item:
            raise ValueError(
                f"context[{i - 1}] must contain 'ordinal' and 'text'"
            )
        ordinal = item["ordinal"]
        if isinstance(ordinal, bool) or not isinstance(ordinal, int):
            raise ValueError(f"context[{i - 1}].ordinal must be an int")
        text = item["text"]
        if not isinstance(text, str):
            raise ValueError(f"context[{i - 1}].text must be a string")
        clean.append({"ordinal": ordinal, "text": text})
    return clean


def build_answer_request(prompt: str, query: str, context: list[dict]) -> dict:
    """The answerer request: query + delivered context, nothing else."""
    return {
        "protocol": PROTOCOL,
        "stage": STAGE_ANSWER,
        "prompt": prompt,
        "query": query,
        "context": _clean_context(context),
    }


def build_judge_request(
    prompt: str,
    query: str,
    gold: dict,
    answer: str,
    context: list[dict],
) -> dict:
    """The judge request: query, gold answer/key points, answer, context."""
    return {
        "protocol": PROTOCOL,
        "stage": STAGE_JUDGE,
        "prompt": prompt,
        "query": query,
        "gold": {
            "answer": gold["answer"],
            "key_points": list(gold["key_points"]),
        },
        "answer": answer,
        "context": _clean_context(context),
    }


# ---------------------------------------------------------------------------
# Protocol validation
# ---------------------------------------------------------------------------


def validate_answer_response(response) -> dict:
    """Validate an answerer response; return the normalised ``{answer}``."""
    if not isinstance(response, dict):
        raise ValueError("response must be a JSON object")
    if "answer" not in response:
        raise ValueError("response is missing field 'answer'")
    answer = response["answer"]
    if not isinstance(answer, str):
        raise ValueError("field 'answer' must be a string")
    return {"answer": answer}


def validate_judge_response(response, key_points: list[str]) -> dict:
    """Validate a judge verdict and enforce the pass rule.

    ``answerable`` must equal ``all key points covered and no contradictions``.
    A mismatch is a malformed verdict, never a score.
    """
    if not isinstance(response, dict):
        raise ValueError("response must be a JSON object")
    for field in (
        "answerable",
        "covered",
        "contradictions",
        "context_sufficient",
        "reason",
    ):
        if field not in response:
            raise ValueError(f"response is missing field '{field}'")

    answerable = response["answerable"]
    if not isinstance(answerable, bool):
        raise ValueError("field 'answerable' must be a boolean")

    raw_covered = response["covered"]
    if not isinstance(raw_covered, list):
        raise ValueError("field 'covered' must be a list")
    covered: list[int] = []
    for index in raw_covered:
        if isinstance(index, bool) or not isinstance(index, int):
            raise ValueError(
                f"field 'covered' contains non-integer index {index!r}"
            )
        if index < 0 or index >= len(key_points):
            raise ValueError(
                f"'covered' index {index} outside 0..{len(key_points) - 1}"
            )
        if index in covered:
            raise ValueError(f"'covered' contains duplicate index {index}")
        covered.append(index)
    covered.sort()

    contradictions = response["contradictions"]
    if not isinstance(contradictions, list):
        raise ValueError("field 'contradictions' must be a list")
    for item in contradictions:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(
                "field 'contradictions' must contain non-empty strings"
            )

    context_sufficient = response["context_sufficient"]
    if not isinstance(context_sufficient, bool):
        raise ValueError("field 'context_sufficient' must be a boolean")

    reason = response["reason"]
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("field 'reason' must be a non-empty string")

    expected = len(covered) == len(key_points) and not contradictions
    if answerable != expected:
        if answerable:
            missing = [
                str(i) for i in range(len(key_points)) if i not in covered
            ]
            if missing:
                raise ValueError(
                    "sets answerable=true but key point(s) "
                    f"{', '.join(missing)} are not covered"
                )
            raise ValueError(
                "sets answerable=true but lists contradictions"
            )
        raise ValueError(
            "sets answerable=false but every key point is covered and there "
            "are no contradictions"
        )

    return {
        "answerable": answerable,
        "covered": covered,
        "contradictions": list(contradictions),
        "context_sufficient": context_sufficient,
        "reason": reason,
    }


# ---------------------------------------------------------------------------
# Subprocess protocol
# ---------------------------------------------------------------------------


def _where(stage: str, query: str | None, mode: str | None) -> str:
    bits = [f"stage={stage}"]
    if query is not None:
        bits.append(f"query={query!r}")
    if mode is not None:
        bits.append(f"mode={mode}")
    return " ".join(bits)


def _first_line(text: str | None, limit: int = 200) -> str:
    line = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    return line[:limit]


def _parse_command(command: str, stage: str) -> list[str]:
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        _fail(f"{stage} command could not be split: {exc}")
    if not argv:
        _fail(f"{stage} command is empty")
    return argv


def run_stage(
    stage: str,
    request: dict,
    command: str,
    *,
    timeout: float = DEFAULT_CMD_TIMEOUT,
    query: str | None = None,
    mode: str | None = None,
) -> dict:
    """Run one stage and return its validated response.

    The request is written as canonical JSON on stdin. Any non-zero exit,
    timeout, empty output, invalid JSON, non-object payload or invalid field is
    a hard ``SystemExit`` naming the stage and query. Nothing is ever recorded
    as ``answerable=false`` because the command misbehaved.
    """
    if stage not in STAGES:
        raise ValueError(f"unknown stage {stage!r}; use one of {STAGES}")
    if query is None:
        query = request.get("query")

    argv = _parse_command(command, stage)
    payload = canonical_json(request).decode("utf-8")

    try:
        proc = subprocess.run(
            argv,
            input=payload,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        _fail(
            f"{stage} command timed out after {timeout}s "
            f"({_where(stage, query, mode)})"
        )
    except FileNotFoundError:
        _fail(
            f"{stage} command not found: {argv[0]!r} "
            f"({_where(stage, query, mode)})"
        )
    except OSError as exc:
        _fail(
            f"{stage} command could not run: {exc} "
            f"({_where(stage, query, mode)})"
        )

    if proc.returncode != 0:
        stderr = _first_line(proc.stderr)
        _fail(
            f"{stage} command exited {proc.returncode} "
            f"({_where(stage, query, mode)}); stderr: {stderr}"
        )

    stdout = (proc.stdout or "").strip()
    if not stdout:
        _fail(
            f"{stage} command returned invalid JSON (empty stdout) "
            f"({_where(stage, query, mode)})"
        )
    try:
        response = json.loads(stdout)
    except json.JSONDecodeError as exc:
        _fail(
            f"{stage} command returned invalid JSON ({exc}) "
            f"({_where(stage, query, mode)})"
        )
    if not isinstance(response, dict):
        _fail(
            f"{stage} command returned invalid JSON (not an object) "
            f"({_where(stage, query, mode)})"
        )

    try:
        if stage == STAGE_ANSWER:
            return validate_answer_response(response)
        key_points = list(
            (request.get("gold") or {}).get("key_points") or []
        )
        return validate_judge_response(response, key_points)
    except ValueError as exc:
        _fail(
            f"{stage} response invalid ({_where(stage, query, mode)}): {exc}"
        )


# ---------------------------------------------------------------------------
# Content-addressed cache
# ---------------------------------------------------------------------------


def _require_mode(mode, where: str) -> None:
    if not isinstance(mode, str) or not mode.strip():
        _fail(f"{where}: mode must be a non-empty string")


def _cache_key_from_hashes(
    stage: str, stage_id: str, request_hash: str, prompt_hash: str, mode: str
) -> str:
    """Hash every input that changes what a cached verdict means.

    ``mode`` is part of the key, not just metadata: two modes can ask the same
    question over different delivered contexts, and without it a record could
    be replayed under a mode it was never produced for.
    """
    return hashlib.sha256(
        canonical_json(
            {
                "protocol": CACHE_PROTOCOL,
                "stage": stage,
                "mode": mode,
                "id": stage_id,
                "request_sha256": request_hash,
                "prompt_sha256": prompt_hash,
            }
        )
    ).hexdigest()


def cache_key(
    stage: str, stage_id: str, request: dict, prompt: str, mode: str
) -> str:
    """The content-addressed key for one stage/mode/request/id/prompt tuple."""
    if stage not in STAGES:
        raise ValueError(f"unknown stage {stage!r}; use one of {STAGES}")
    _require_mode(mode, stage)
    return _cache_key_from_hashes(
        stage, stage_id, request_sha256(request), sha256_text(prompt), mode
    )


def cache_entry_path(
    cache_dir: str | os.PathLike[str], stage: str, key: str
) -> Path:
    return Path(cache_dir) / stage / f"{key}.json"


def _validate_cache_payload(
    data,
    *,
    path: Path,
    stage: str,
    stage_id: str,
    request_hash: str,
    prompt_hash: str,
    mode: str,
    key_points: list[str] | None,
) -> dict:
    if not isinstance(data, dict):
        _fail(f"cache entry {display_path(path)} is not a JSON object")
    if data.get("protocol") != CACHE_PROTOCOL:
        _fail(
            f"cache entry {display_path(path)} has protocol "
            f"{data.get('protocol')!r}, expected {CACHE_PROTOCOL!r}"
        )
    if data.get("stage") != stage:
        _fail(
            f"cache entry {display_path(path)} has stage "
            f"{data.get('stage')!r}, expected {stage!r}"
        )
    if data.get("id") != stage_id:
        _fail(
            f"cache entry {display_path(path)} has id {data.get('id')!r}, "
            f"expected {stage_id!r}"
        )
    if data.get("request_sha256") != request_hash:
        _fail(
            f"cache entry {display_path(path)} has request_sha256 "
            f"{data.get('request_sha256')!r}, expected {request_hash!r}"
        )
    if data.get("prompt_sha256") != prompt_hash:
        _fail(
            f"cache entry {display_path(path)} has prompt_sha256 "
            f"{data.get('prompt_sha256')!r}, expected {prompt_hash!r}"
        )
    if data.get("mode") != mode:
        _fail(
            f"cache entry {display_path(path)} has mode "
            f"{data.get('mode')!r}, expected {mode!r}"
        )

    expected_key = _cache_key_from_hashes(
        stage, stage_id, request_hash, prompt_hash, mode
    )
    if data.get("key") != expected_key:
        _fail(
            f"cache entry {display_path(path)} has key {data.get('key')!r}, "
            f"expected {expected_key!r}"
        )
    if path.stem != expected_key:
        _fail(
            f"cache entry {display_path(path)} is filed under "
            f"{path.stem!r}, expected {expected_key!r}"
        )

    response = data.get("response")
    try:
        if stage == STAGE_ANSWER:
            return validate_answer_response(response)
        return validate_judge_response(response, list(key_points or []))
    except ValueError as exc:
        _fail(f"cache entry {display_path(path)} is invalid: {exc}")


def read_cache_entry_by_key(
    path: str | os.PathLike[str],
    *,
    stage: str,
    stage_id: str,
    request_hash: str,
    prompt_hash: str,
    mode: str,
    key_points: list[str] | None = None,
) -> dict:
    """Load, verify and re-validate one cache entry by its file path."""
    return read_cache_entry_payload_by_key(
        path,
        stage=stage,
        stage_id=stage_id,
        request_hash=request_hash,
        prompt_hash=prompt_hash,
        mode=mode,
        key_points=key_points,
    )[0]


def read_cache_entry_payload_by_key(
    path: str | os.PathLike[str],
    *,
    stage: str,
    stage_id: str,
    request_hash: str,
    prompt_hash: str,
    mode: str,
    key_points: list[str] | None = None,
) -> tuple[dict, dict | None]:
    """Load one cache entry; return ``(response, delivery-or-None)``.

    The delivery block is optional because older entries and unit-test
    fixtures are written without one. Replay requires it on the judge entry,
    which is where the recorded delivered context lives.
    """
    p = Path(path)
    if not p.is_file():
        _fail(f"cache entry not found: {display_path(p)}")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        _fail(f"cache entry {display_path(p)} is not valid JSON: {exc}")
    response = _validate_cache_payload(
        data,
        path=p,
        stage=stage,
        stage_id=stage_id,
        request_hash=request_hash,
        prompt_hash=prompt_hash,
        mode=mode,
        key_points=key_points,
    )
    delivery = data.get("delivery")
    if delivery is not None:
        try:
            delivery = normalize_delivery(
                delivery, f"cache entry {display_path(p)}"
            )
        except ValueError as exc:
            _fail(str(exc))
    return response, delivery


def read_cache_entry(
    cache_dir: str | os.PathLike[str],
    *,
    stage: str,
    stage_id: str,
    request: dict,
    prompt: str,
    mode: str,
    key_points: list[str] | None = None,
) -> dict | None:
    """Return a verified cache response, or ``None`` on a miss."""
    key = cache_key(stage, stage_id, request, prompt, mode)
    path = cache_entry_path(cache_dir, stage, key)
    if not path.is_file():
        return None
    return read_cache_entry_by_key(
        path,
        stage=stage,
        stage_id=stage_id,
        request_hash=request_sha256(request),
        prompt_hash=sha256_text(prompt),
        mode=mode,
        key_points=key_points,
    )


def write_cache_entry(
    cache_dir: str | os.PathLike[str],
    *,
    stage: str,
    stage_id: str,
    request: dict,
    prompt: str,
    mode: str,
    response: dict,
    delivery: dict | None = None,
) -> str:
    """Write one verified cache entry atomically and return its key.

    ``delivery`` is optional because the cache is used by unit tests with
    synthetic requests. When provided it is stored (and re-validated) with the
    entry, so a replay can recompute the delivery record from the cache rather
    than believe the report.
    """
    if stage not in STAGES:
        raise ValueError(f"unknown stage {stage!r}; use one of {STAGES}")
    try:
        if stage == STAGE_ANSWER:
            normalised = validate_answer_response(response)
        else:
            key_points = list(
                (request.get("gold") or {}).get("key_points") or []
            )
            normalised = validate_judge_response(response, key_points)
    except ValueError as exc:
        _fail(f"refusing to cache a malformed {stage} response: {exc}")

    req_hash = request_sha256(request)
    prompt_hash = sha256_text(prompt)
    key = _cache_key_from_hashes(stage, stage_id, req_hash, prompt_hash, mode)
    payload = {
        "protocol": CACHE_PROTOCOL,
        "stage": stage,
        "mode": mode,
        "id": stage_id,
        "key": key,
        "request_sha256": req_hash,
        "prompt_sha256": prompt_hash,
        "response": normalised,
    }
    if delivery is not None:
        try:
            payload["delivery"] = normalize_delivery(
                delivery, f"{stage} cache entry"
            )
        except ValueError as exc:
            _fail(str(exc))

    path = cache_entry_path(cache_dir, stage, key)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{key}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return key


def run_stage_cached(
    stage: str,
    request: dict,
    *,
    stage_id: str,
    prompt: str,
    cache_dir: str | os.PathLike[str],
    command: str | None,
    readonly: bool = False,
    timeout: float = DEFAULT_CMD_TIMEOUT,
    query: str | None = None,
    mode: str | None = None,
    delivery: dict | None = None,
) -> tuple[dict, str, dict | None]:
    """Cache-aware ``run_stage``; returns ``(response, key, delivery)``.

    A hit never runs the command. In ``readonly`` mode a miss is a hard error
    and the command is never executed, even if one was supplied. ``delivery``
    is stored with a freshly written entry (the judge call records it) so
    replay can recompute the delivery record instead of trusting the report.

    On a hit the returned delivery is the block stored with that entry, not the
    freshly computed one. The judge request hash covers the delivered
    ``{ordinal, text}`` context but not the walk metadata (``chunk_ids`` and the
    stopping point), so re-running with a different ``--answerable-top-k`` can
    produce the same context and thus the same cache key while the new walk
    would record a different ``stop``. Returning the stored block keeps the
    record and its cache entry in agreement; the caller must therefore use the
    returned delivery, not the one it passed in.
    """
    if stage not in STAGES:
        raise ValueError(f"unknown stage {stage!r}; use one of {STAGES}")
    if query is None:
        query = request.get("query")
    if cache_dir is None:
        _fail(f"{stage} cache directory is required")
    _require_mode(mode, stage)

    req_hash = request_sha256(request)
    prompt_hash = sha256_text(prompt)
    key = _cache_key_from_hashes(stage, stage_id, req_hash, prompt_hash, mode)
    path = cache_entry_path(cache_dir, stage, key)
    if path.is_file():
        cached, cached_delivery = read_cache_entry_payload_by_key(
            path,
            stage=stage,
            stage_id=stage_id,
            request_hash=req_hash,
            prompt_hash=prompt_hash,
            mode=mode,
            key_points=(
                list((request.get("gold") or {}).get("key_points") or [])
                if stage == STAGE_JUDGE
                else None
            ),
        )
        # A judge entry written before the delivery block became required
        # cannot support a replayable report. Treat it as a miss so a
        # re-record re-asks and rewrites it; never return a hit that would
        # make the report its own replay rejects. Only the judge stage needs
        # the block, and only when the caller has one to store.
        stale_judge_entry = (
            stage == STAGE_JUDGE
            and cached_delivery is None
            and delivery is not None
        )
        if not stale_judge_entry:
            return cached, key, cached_delivery
        if readonly:
            _fail(
                f"cache entry {display_path(path)} has no delivery block; "
                "--judge-cache-readonly cannot repair a pre-delivery entry"
            )

    if readonly:
        _fail(
            f"cache miss for query {query!r} at {display_path(path)}; "
            "--judge-cache-readonly refuses to run the command"
        )
    if not command:
        _fail(
            f"{stage} command is required on a cache miss "
            f"({_where(stage, query, mode)})"
        )

    response = run_stage(
        stage, request, command, timeout=timeout, query=query, mode=mode
    )
    written_key = write_cache_entry(
        cache_dir,
        stage=stage,
        stage_id=stage_id,
        request=request,
        prompt=prompt,
        mode=mode,
        response=response,
        delivery=delivery,
    )
    if written_key != key:
        _fail(
            f"{stage} cache key changed between read and write "
            f"({key} != {written_key})"
        )
    return response, key, delivery


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------


def _rate(values: list[bool], label: str) -> float:
    if not values:
        raise ValueError(f"cannot compute {label} over zero records")
    return sum(1 for value in values if value) / len(values)


def aggregate_answerable(per_query: list[dict]) -> dict:
    """Aggregate per-query verdicts.

    ``per_query`` records need ``kind`` (non-empty str), ``answerable`` (bool)
    and ``context_sufficient`` (bool). Pooled rates are over all queries; the
    macro rate is the unweighted mean over kinds, mirroring the retrieval macro
    rule. A rate is never emitted for ``n == 0``.
    """
    n = len(per_query)
    if n == 0:
        raise ValueError("cannot aggregate answerable verdicts: n == 0")

    by_kind: dict[str, list[dict]] = {}
    for i, record in enumerate(per_query):
        kind = record.get("kind")
        if not isinstance(kind, str) or not kind.strip():
            raise ValueError(f"per_query[{i}].kind must be a non-empty string")
        answerable = record.get("answerable")
        if not isinstance(answerable, bool):
            raise ValueError(f"per_query[{i}].answerable must be a boolean")
        sufficient = record.get("context_sufficient")
        if not isinstance(sufficient, bool):
            raise ValueError(
                f"per_query[{i}].context_sufficient must be a boolean"
            )
        by_kind.setdefault(kind, []).append(record)

    by_kind_metrics = {}
    for kind in sorted(by_kind):
        records = by_kind[kind]
        by_kind_metrics[kind] = {
            "n": len(records),
            "answerable_rate": _rate(
                [r["answerable"] for r in records], "answerable_rate"
            ),
            "context_sufficient_rate": _rate(
                [r["context_sufficient"] for r in records],
                "context_sufficient_rate",
            ),
        }

    n_kinds = len(by_kind_metrics)
    macro = {
        "n_kinds": n_kinds,
        "answerable_rate": sum(
            m["answerable_rate"] for m in by_kind_metrics.values()
        )
        / n_kinds,
        "context_sufficient_rate": sum(
            m["context_sufficient_rate"] for m in by_kind_metrics.values()
        )
        / n_kinds,
    }

    return {
        "n": n,
        "answerable_rate": _rate(
            [r["answerable"] for r in per_query], "answerable_rate"
        ),
        "context_sufficient_rate": _rate(
            [r["context_sufficient"] for r in per_query],
            "context_sufficient_rate",
        ),
        "by_kind": by_kind_metrics,
        "macro": macro,
    }


# ---------------------------------------------------------------------------
# Report payload
# ---------------------------------------------------------------------------


def _excluded_fields(record: dict) -> dict:
    """The recorded verdict of one ambiguous-gold query, in headline order."""
    return {
        "query": record["query"],
        "kind": record["kind"],
        "answerable": record["answerable"],
        "covered": list(record["covered"]),
        "contradictions": list(record["contradictions"]),
        "context_sufficient": record["context_sufficient"],
        "reason": record["reason"],
    }


def build_answerable_payload(
    mode_results: dict[str, list[dict]],
    *,
    answerer_id: str,
    judge_id: str,
    answerer_prompt: str,
    judge_prompt: str,
    answerer_prompt_path: str,
    judge_prompt_path: str,
    answers_path: str,
    answers_sha256: str,
    golden_set: str,
    golden_set_sha256: str,
    config_path: str,
    model_name: str,
    dimensions: int,
    cutoffs: list[int],
    budget: int,
    budget_origin: str,
    answerable_top_k: int,
    cache_dir: str,
    cmd_timeout: int,
    ambiguous: dict[str, str] | None = None,
    queries_count: int | None = None,
    generated_at: str | None = None,
) -> dict:
    """Build the ``answerable/1`` report payload.

    ``mode_results`` maps a full mode label (``dense``, ``hybrid+toc`` ...) to
    its per-query verdict records. Each record must carry the report fields
    (``query``, ``kind``, ``gold_sha256``, ``context_sha256``, ``chunk_ids``,
    ``delivered_chars``, ``stop``, ``missing_chunk``, ``answer``,
    ``answerable``, ``covered``, ``contradictions``, ``context_sufficient``,
    ``reason``, ``answer_key``, ``judge_key``, ``answer_request_sha256``,
    ``judge_request_sha256``).

    ``ambiguous`` maps a query to the note from ``answers.yaml``. Each flagged
    query stays in ``per_query`` and in the full-set aggregates, but is kept out
    of the mode's ``headline`` aggregate and shown once in ``excluded``: the
    headline then does not depend on which reading the judge took of an
    ambiguous gold answer. Every mode must cover the same query set exactly
    once, so the headline cannot be built by dropping records.

    The executed mode labels (including ``+toc``) are recorded verbatim as
    ``modes``. Replay requires each report entry to name a recorded mode
    exactly once, so a whole mode cannot be dropped, renamed or duplicated.
    """
    _validate_budget(budget)
    if not mode_results:
        raise ValueError("mode_results must contain at least one mode")
    modes = list(mode_results)
    for mode in modes:
        if not isinstance(mode, str) or not mode.strip():
            raise ValueError("each mode label must be a non-empty string")
    ambiguous = dict(ambiguous or {})
    for query, note in ambiguous.items():
        if (
            not isinstance(query, str)
            or not isinstance(note, str)
            or not note.strip()
        ):
            raise ValueError(
                "ambiguous must map a query string to a non-empty note"
            )

    reports = []
    first_n = None
    first_queries: list[str] = []
    for mode, mode_records in mode_results.items():
        records = list(mode_records)
        queries_in_mode = [record.get("query") for record in records]
        if len(set(queries_in_mode)) != len(queries_in_mode):
            raise ValueError(f"mode {mode!r} repeats a query")
        if not first_queries:
            first_queries = list(queries_in_mode)
        elif set(queries_in_mode) != set(first_queries):
            raise ValueError(
                f"mode {mode!r} does not cover the same queries as the "
                "first mode"
            )
        aggregate = aggregate_answerable(records)
        if first_n is None:
            first_n = aggregate["n"]
        elif aggregate["n"] != first_n:
            raise ValueError(
                f"mode {mode!r} has {aggregate['n']} verdicts, expected {first_n}"
            )

        missing_ambiguous = sorted(set(ambiguous) - set(queries_in_mode))
        if missing_ambiguous:
            raise ValueError(
                f"mode {mode!r} has no record for ambiguous gold queries "
                f"{missing_ambiguous}"
            )
        included = [
            record for record in records if record["query"] not in ambiguous
        ]
        if not included:
            raise ValueError("every query is flagged ambiguous; no headline")
        headline = aggregate_answerable(included)
        excluded = [
            _excluded_fields(record)
            for record in records
            if record["query"] in ambiguous
        ]

        reports.append(
            {
                "mode": mode,
                "n": aggregate["n"],
                "answerable_rate": aggregate["answerable_rate"],
                "context_sufficient_rate": aggregate[
                    "context_sufficient_rate"
                ],
                "by_kind": aggregate["by_kind"],
                "macro": aggregate["macro"],
                "headline": {
                    "n": headline["n"],
                    "answerable_rate": headline["answerable_rate"],
                    "context_sufficient_rate": headline[
                        "context_sufficient_rate"
                    ],
                    "by_kind": headline["by_kind"],
                    "macro": headline["macro"],
                },
                "excluded": excluded,
                "per_query": [dict(record) for record in records],
            }
        )

    if queries_count is None:
        queries_count = first_n or 0
    elif first_n is not None and queries_count != first_n:
        raise ValueError(
            f"queries count {queries_count} does not match the {first_n} "
            "verdicts recorded per mode"
        )

    first_kinds = {}
    for mode_records in mode_results.values():
        for record in mode_records:
            first_kinds.setdefault(record["query"], record["kind"])

    return {
        "schema": REPORT_SCHEMA,
        "protocol": PROTOCOL,
        "generated_at": generated_at or datetime.now(UTC).isoformat(),
        "golden_set": display_path(golden_set),
        "golden_set_sha256": golden_set_sha256,
        "answers": display_path(answers_path),
        "answers_sha256": answers_sha256,
        "config": display_path(config_path),
        "model": model_name,
        "dimensions": dimensions,
        "queries": queries_count,
        "modes": modes,
        "cutoffs": list(cutoffs),
        "headline": {
            "n": len(first_queries) - len(ambiguous),
            "excluded": [
                {
                    "query": query,
                    "kind": first_kinds[query],
                    "reason": ambiguous[query],
                }
                for query in sorted(ambiguous)
            ],
            "rule": HEADLINE_RULE,
        },
        "budget": {
            "unit": DELIVERY_UNIT,
            "value": budget,
            "origin": budget_origin,
        },
        "delivery": {
            "unit": DELIVERY_UNIT,
            "evidence": DELIVERY_EVIDENCE,
            "return_mode": DELIVERY_RETURN_MODE,
            "rule": DELIVERY_RULE,
            # The walk may draw from this many results, independent of the
            # retrieval cutoffs, so the budget is what stops it.
            "top_k": answerable_top_k,
        },
        "measures": MEASURES,
        "answerer": {
            "id": answerer_id,
            "prompt": display_path(answerer_prompt_path),
            "prompt_sha256": sha256_text(answerer_prompt),
        },
        "judge": {
            "id": judge_id,
            "prompt": display_path(judge_prompt_path),
            "prompt_sha256": sha256_text(judge_prompt),
        },
        "cache_dir": display_path(cache_dir),
        "cmd_timeout": cmd_timeout,
        "reports": reports,
    }


# ---------------------------------------------------------------------------
# Replay (no index, no model, no subprocess)
# ---------------------------------------------------------------------------


def report_paths(payload: dict) -> list[tuple[str, str]]:
    """Every path string the report records, with the field that holds it."""
    if not isinstance(payload, dict):
        return []
    fields = [
        ("answers", payload.get("answers")),
        ("golden_set", payload.get("golden_set")),
        ("config", payload.get("config")),
        ("cache_dir", payload.get("cache_dir")),
    ]
    for stage in ("answerer", "judge"):
        block = payload.get(stage)
        if isinstance(block, dict):
            fields.append((f"{stage}.prompt", block.get("prompt")))
    return [(name, value) for name, value in fields if isinstance(value, str)]


# The report records the stage id verbatim, and it is the model identity, not
# a path: ``<provider>:<model>@tempN`` per the answerable README. Anything else
# (a home path, a URL, a bare host:port) would publish a machine identity in a
# tracked artifact.
_STAGE_ID_RE = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9._-]*:[A-Za-z0-9][A-Za-z0-9._/-]*@temp\d+"
)


def public_identity_fields(payload: dict) -> list[tuple[str, str]]:
    """Every free-form identity string the report records, with its field."""
    if not isinstance(payload, dict):
        return []
    fields = [("model", payload.get("model"))]
    for stage in ("answerer", "judge"):
        block = payload.get(stage)
        if isinstance(block, dict):
            fields.append((f"{stage}.id", block.get("id")))
    return [(name, value) for name, value in fields if isinstance(value, str)]


def require_public_report_paths(payload: dict, *, destination: str) -> None:
    """Refuse to write a tracked report that names a machine path or identity.

    A report written inside this repository is public. Its recorded paths must
    be repository-relative, so a run from an absolute ``--config``,
    ``--answers``, ``--judge-cache`` or an outside-repo cache cannot publish a
    home or host path. The free-form ``model`` and stage ``id`` strings are
    checked too: a local model path, a URL or a bare ``host:port`` identity
    would leak the same information even though it is not a file path. A report
    written outside the repository (a scratch run, a test) keeps whatever
    values it was given.
    """
    destination_path = canonical_path(destination)
    if not destination_path.is_relative_to(_REPO_ROOT):
        return
    for name, value in report_paths(payload):
        path = Path(value)
        if path.is_absolute() or value.startswith("~") or ".." in path.parts:
            _fail(
                f"refusing to write {display_path(destination_path)}: field "
                f"{name!r} records {value!r}, which is not repository-relative. "
                "Pass repository-relative paths to --answers, --judge-cache "
                "and --config."
            )
    for name, value in public_identity_fields(payload):
        path = Path(value)
        windows_drive = re.match(r"^[A-Za-z]:[\\/]", value) is not None
        if (
            path.is_absolute()
            or value.startswith("~")
            or ".." in path.parts
            or "://" in value
            or windows_drive
        ):
            _fail(
                f"refusing to write {display_path(destination_path)}: field "
                f"{name!r} records {value!r}, which is not repository-relative. "
                "Pass a repository-relative model path and stage identities."
            )
        if name in ("answerer.id", "judge.id") and not _STAGE_ID_RE.fullmatch(
            value
        ):
            _fail(
                f"refusing to write {display_path(destination_path)}: field "
                f"{name!r} records {value!r}, which is not a "
                "<provider>:<model>@tempN identity."
            )


def _resolve_report_path(value: str) -> Path:
    p = Path(value)
    if p.is_absolute():
        return p
    return _REPO_ROOT / p


# ---------------------------------------------------------------------------
# Golden-set kinds
# ---------------------------------------------------------------------------

# One definition, shared with ``eval_retrieval`` (which imports this module).
# The recording path and replay must agree on the precedence below, or a report
# recorded from a ``kind:<value>`` notes token cannot be replayed.
_KIND_RE = re.compile(r"kind\s*[:=]\s*([A-Za-z0-9_-]+)")


def extract_kind(raw: dict) -> str:
    """Kind precedence: explicit field > notes token > default."""
    explicit = raw.get("kind")
    if explicit:
        return str(explicit).strip().lower()
    notes = str(raw.get("notes", ""))
    match = _KIND_RE.search(notes)
    if match:
        return match.group(1).strip().lower()
    return "uncategorized"


def _load_golden_kinds(path: Path) -> dict[str, str]:
    """Read only ``query`` and ``kind`` from a golden set (no eval_retrieval import)."""
    if not path.is_file():
        _fail(f"golden set not found: {display_path(path)}")
    try:
        import yaml  # type: ignore
    except ImportError:
        _fail("PyYAML not installed; the golden set must be YAML")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        _fail(f"golden set {display_path(path)} is not valid YAML: {exc}")
    queries = data.get("queries") if isinstance(data, dict) else data
    if not isinstance(queries, list):
        _fail(f"golden set {display_path(path)} has no query list")
    kinds = {}
    for raw in queries:
        # A bare string is a query with no notes, so its kind is the default;
        # the recording path normalises it the same way.
        if isinstance(raw, str):
            raw = {"query": raw}
        if not isinstance(raw, dict) or not raw.get("query"):
            _fail(f"golden set {display_path(path)} has a query without 'query'")
        query = str(raw["query"]).strip()
        kinds[query] = extract_kind(raw)
    return kinds


def replay_answerable_report(
    report_path: str | os.PathLike[str],
    *,
    expected_modes: tuple[str, ...] | list[str] | None = None,
    expected_answers_sha256: str | None = None,
    expected_golden_sha256: str | None = None,
) -> dict:
    """Recompute an ``answerable/1`` report from its cache and data files.

    Reads only the report, the cache entries, ``answers.yaml``, ``golden.yaml``
    and the two prompt files. It never builds an index, calls a model or spawns
    a command. Any metadata mismatch, malformed cached verdict, tampered rate or
    hash mismatch is a hard error.

    Membership is locked: every mode must record each golden query exactly once
    (no omissions, no duplicates) and ``n`` must equal the recorded ``queries``
    count and the golden-set size, so a failing record cannot be dropped to
    raise a rate. The recorded ``modes`` list must name every reported mode
    exactly once, so a whole mode cannot be dropped, renamed or duplicated.

    The report names its own answers/golden files and records their hashes, so
    on its own that membership is self-referential: a report rewired to a
    trimmed pool, or to a mode list with a whole mode removed from both lists,
    is internally consistent. Callers checking a published artifact must pass
    the canonical expectations. ``expected_answers_sha256`` and
    ``expected_golden_sha256`` must equal the hashes of the files the report
    actually names, and ``expected_modes`` must equal the recorded mode set;
    a mismatch is a hard error. The checked-in Stage B replay test pins all
    three, so editing the report together with its data files cannot shrink
    the pool or drop a mode.

    The ``headline`` aggregate is recomputed over every query the
    hashed answers file flags ``ambiguous`` removed, and the ``excluded``
    records must match that flagged set exactly.

    The delivery record is verified against the judge cache entry, which
    carries the delivered ``{ordinal, text}`` context the verdict was produced
    from: ``context_sha256``, ``delivered_chars``, ``chunk_ids``, ``stop`` and
    ``missing_chunk`` are recomputed from it, both stage requests are rebuilt
    from it, and the recorded request hashes and cache keys must be the ones
    those requests produce. A shortened chunk list, a fabricated stop, a zeroed
    hash or an entry without a delivery block is a hard error. Replay proves
    the record is internally consistent with the checked-in cache and with the
    context stored there; it cannot prove the cache entries came from a model
    (they are unsigned), so it is a consistency check, not an attestation.

    Returns ``{"queries": <n>, "reports": [<recomputed mode aggregates>]}``.
    """
    report_file = Path(report_path)
    if not report_file.is_file():
        _fail(f"answerable report not found: {display_path(report_file)}")
    try:
        report = json.loads(report_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        _fail(f"answerable report {display_path(report_file)} is not JSON: {exc}")
    if not isinstance(report, dict):
        _fail(f"answerable report {display_path(report_file)} is not an object")
    if report.get("schema") != REPORT_SCHEMA:
        _fail(
            f"answerable report schema {report.get('schema')!r}, "
            f"expected {REPORT_SCHEMA!r}"
        )
    if report.get("protocol") != PROTOCOL:
        _fail(
            f"answerable report protocol {report.get('protocol')!r}, "
            f"expected {PROTOCOL!r}"
        )

    for key in (
        "answers",
        "answers_sha256",
        "golden_set",
        "golden_set_sha256",
        "cache_dir",
        "answerer",
        "judge",
    ):
        if key not in report:
            _fail(f"answerable report is missing {key!r}")
    for key in ("answers", "golden_set", "cache_dir"):
        if not isinstance(report[key], str) or not report[key].strip():
            _fail(
                f"answerable report {key!r} must be a non-empty string path, "
                f"got {report[key]!r}"
            )
    for stage_key in ("answerer", "judge"):
        block = report[stage_key]
        if not isinstance(block, dict):
            _fail(
                f"answerable report {stage_key} block must be an object, "
                f"got {type(block).__name__}"
            )
        for field in ("id", "prompt", "prompt_sha256"):
            if field not in block:
                _fail(
                    f"answerable report {stage_key} block is missing {field!r}"
                )
            if not isinstance(block[field], str) or not block[field].strip():
                _fail(
                    f"answerable report {stage_key}.{field} must be a "
                    f"non-empty string, got {block[field]!r}"
                )

    budget_block = report.get("budget")
    if not isinstance(budget_block, dict):
        _fail("answerable report is missing its budget block")
    budget_value = budget_block.get("value")
    if (
        not isinstance(budget_value, int)
        or isinstance(budget_value, bool)
        or budget_value < 1
    ):
        _fail("answerable report budget.value must be a positive integer")
    delivery_block = report.get("delivery")
    if not isinstance(delivery_block, dict):
        _fail("answerable report is missing its delivery block")
    top_k = delivery_block.get("top_k")
    if not isinstance(top_k, int) or isinstance(top_k, bool) or top_k < 1:
        _fail(
            "answerable report delivery.top_k must be a positive integer "
            "(the walk's depth, independent of the cutoffs)"
        )

    answers_path = _resolve_report_path(report["answers"])
    golden_path = _resolve_report_path(report["golden_set"])
    cache_dir = _resolve_report_path(report["cache_dir"])

    if not answers_path.is_file():
        _fail(f"answers file not found: {display_path(answers_path)}")
    actual_answers_hash = sha256_text(answers_path.read_text(encoding="utf-8"))
    if actual_answers_hash != report["answers_sha256"]:
        _fail(
            f"answers file {display_path(answers_path)} has sha256 "
            f"{actual_answers_hash}, report records {report['answers_sha256']}"
        )
    if (
        expected_answers_sha256 is not None
        and actual_answers_hash != expected_answers_sha256
    ):
        _fail(
            f"answers file {display_path(answers_path)} has sha256 "
            f"{actual_answers_hash}, which does not match the canonical "
            f"answers hash {expected_answers_sha256}; the report cannot "
            "shrink the reviewed pool"
        )

    if not golden_path.is_file():
        _fail(f"golden set not found: {display_path(golden_path)}")
    actual_golden_hash = sha256_text(golden_path.read_text(encoding="utf-8"))
    if actual_golden_hash != report["golden_set_sha256"]:
        _fail(
            f"golden set {display_path(golden_path)} has sha256 "
            f"{actual_golden_hash}, report records "
            f"{report['golden_set_sha256']}"
        )
    if (
        expected_golden_sha256 is not None
        and actual_golden_hash != expected_golden_sha256
    ):
        _fail(
            f"golden set {display_path(golden_path)} has sha256 "
            f"{actual_golden_hash}, which does not match the canonical golden "
            f"hash {expected_golden_sha256}; the report cannot shrink the "
            "reviewed pool"
        )

    prompt_texts = {}
    for stage_key in ("answerer", "judge"):
        prompt_path = _resolve_report_path(report[stage_key]["prompt"])
        if not prompt_path.is_file():
            _fail(f"prompt not found: {display_path(prompt_path)}")
        prompt_text = prompt_path.read_text(encoding="utf-8")
        prompt_hash = sha256_text(prompt_text)
        if prompt_hash != report[stage_key]["prompt_sha256"]:
            _fail(
                f"{stage_key} prompt {display_path(prompt_path)} has sha256 "
                f"{prompt_hash}, report records "
                f"{report[stage_key]['prompt_sha256']}"
            )
        prompt_texts[stage_key] = prompt_text

    answers = load_answers(str(answers_path))
    golden_kinds = _load_golden_kinds(golden_path)
    check_answers_cover_golden(
        answers,
        [{"query": query} for query in golden_kinds],
        answers_path,
    )
    ambiguous = ambiguous_gold(answers)

    expected_queries = report.get("queries")
    if isinstance(expected_queries, bool) or not isinstance(expected_queries, int):
        _fail(
            "answerable report must record an integer 'queries' count; the "
            "membership lock has nothing to compare against"
        )
    if expected_queries != len(golden_kinds):
        _fail(
            f"report records {expected_queries} queries but the golden set has "
            f"{len(golden_kinds)}"
        )

    recorded_modes = report.get("modes")
    if not isinstance(recorded_modes, list) or not recorded_modes:
        _fail(
            "answerable report must record the executed modes as a non-empty "
            "'modes' list; the mode-set lock has nothing to compare against"
        )
    for mode in recorded_modes:
        if not isinstance(mode, str) or not mode.strip():
            _fail("answerable report 'modes' must be non-empty strings")
    if len(set(recorded_modes)) != len(recorded_modes):
        _fail(
            f"answerable report records a mode more than once: {recorded_modes}"
        )

    if expected_modes is not None:
        canonical_modes = list(expected_modes)
        if (
            not canonical_modes
            or any(
                not isinstance(mode, str) or not mode.strip()
                for mode in canonical_modes
            )
            or len(set(canonical_modes)) != len(canonical_modes)
        ):
            _fail(
                "expected_modes must be a non-empty list of unique mode labels"
            )
        if sorted(recorded_modes) != sorted(canonical_modes):
            _fail(
                f"answerable report records the executed modes "
                f"{recorded_modes} but the canonical mode set is "
                f"{canonical_modes}; a whole mode cannot be dropped from both "
                "lists"
            )

    headline = report.get("headline")
    if not isinstance(headline, dict):
        _fail("answerable report is missing the 'headline' block")
    if headline.get("rule") != HEADLINE_RULE:
        _fail(
            f"answerable report headline rule {headline.get('rule')!r}, "
            f"expected {HEADLINE_RULE!r}"
        )
    expected_headline_n = len(golden_kinds) - len(ambiguous)
    if headline.get("n") != expected_headline_n:
        _fail(
            f"report headline records n={headline.get('n')!r} but "
            f"{expected_headline_n} golden queries are not flagged ambiguous"
        )
    reported_excluded = {}
    raw_excluded = headline.get("excluded")
    if not isinstance(raw_excluded, list):
        _fail("answerable report headline 'excluded' must be a list")
    for i, item in enumerate(raw_excluded):
        where = f"report headline excluded[{i}]"
        if not isinstance(item, dict):
            _fail(f"{where} is not an object")
        query = item.get("query")
        if not isinstance(query, str):
            _fail(f"{where} has no string 'query'")
        if query in reported_excluded:
            _fail(f"{where}: query {query!r} is listed more than once")
        reported_excluded[query] = item
    if sorted(reported_excluded) != sorted(ambiguous):
        _fail(
            f"report headline excludes {sorted(reported_excluded)} but the "
            f"answers file flags {sorted(ambiguous)} as ambiguous"
        )
    for query, note in sorted(ambiguous.items()):
        item = reported_excluded[query]
        if item.get("reason") != note:
            _fail(
                f"report headline exclusion for {query!r} records reason "
                f"{item.get('reason')!r}, answers.yaml says {note!r}"
            )
        if item.get("kind") != golden_kinds.get(query):
            _fail(
                f"report headline exclusion for {query!r} records kind "
                f"{item.get('kind')!r}, golden set says "
                f"{golden_kinds.get(query)!r}"
            )

    reports = []
    report_modes = []
    for mode_report in report.get("reports") or []:
        mode = mode_report.get("mode")
        if not mode:
            _fail("a report entry is missing 'mode'")
        if mode in report_modes:
            _fail(
                f"answerable report records mode {mode!r} more than once; "
                "each executed mode must appear exactly once"
            )
        report_modes.append(mode)
        per_query = mode_report.get("per_query")
        if not isinstance(per_query, list) or not per_query:
            _fail(f"report mode {mode!r} has no per_query records")

        recomputed = []
        seen = []
        for i, record in enumerate(per_query):
            where = f"report mode {mode!r} per_query[{i}]"
            if not isinstance(record, dict):
                _fail(f"{where} is not an object")
            query = record.get("query")
            if not isinstance(query, str):
                _fail(f"{where} has no string 'query'")
            if query in seen:
                _fail(
                    f"{where}: query {query!r} appears more than once in mode "
                    f"{mode!r}; each golden query must be recorded exactly once"
                )
            seen.append(query)
            if query not in answers:
                _fail(f"{where}: query {query!r} has no gold answer")
            gold = answers[query]
            kind = golden_kinds.get(query)
            if kind is None:
                _fail(f"{where}: query {query!r} is not in the golden set")
            if record.get("kind") != kind:
                _fail(
                    f"{where}: kind {record.get('kind')!r} does not match "
                    f"the golden kind {kind!r}"
                )
            # The mode is part of the cache key, so a record carried over from
            # another mode fails here even if its own hashes are intact.
            if record.get("mode") != mode:
                _fail(
                    f"{where}: record mode {record.get('mode')!r} does not "
                    f"match the report mode {mode!r}"
                )

            delivered_chars = record.get("delivered_chars")
            if (
                not isinstance(delivered_chars, int)
                or isinstance(delivered_chars, bool)
                or delivered_chars < 0
            ):
                _fail(f"{where}: delivered_chars must be a non-negative int")
            if delivered_chars > budget_value:
                _fail(
                    f"{where}: delivered_chars {delivered_chars} exceeds the "
                    f"recorded budget {budget_value}"
                )
            chunk_ids = record.get("chunk_ids")
            if not isinstance(chunk_ids, list) or not all(
                isinstance(chunk_id, str) and chunk_id for chunk_id in chunk_ids
            ):
                _fail(f"{where}: chunk_ids must be a list of non-empty strings")
            stop = record.get("stop")
            if not isinstance(stop, dict) or stop.get("reason") not in (
                "budget",
                "missing",
                "end",
            ):
                _fail(
                    f"{where}: stop must be an object with reason "
                    "'budget', 'missing' or 'end'"
                )
            missing_chunk = record.get("missing_chunk")
            if stop.get("reason") == "missing":
                if not isinstance(missing_chunk, str) or not missing_chunk:
                    _fail(f"{where}: a missing stop must name missing_chunk")
            elif missing_chunk is not None:
                _fail(
                    f"{where}: missing_chunk is set but the stop reason is "
                    f"{stop.get('reason')!r}"
                )

            recorded_gold_hash = record.get("gold_sha256")
            actual_gold_hash = gold_sha256(gold)
            if recorded_gold_hash != actual_gold_hash:
                _fail(
                    f"{where}: gold_sha256 does not match the current "
                    f"answers.yaml ({recorded_gold_hash!r} != "
                    f"{actual_gold_hash!r})"
                )

            answer_key = record.get("answer_key")
            judge_key = record.get("judge_key")
            if not isinstance(answer_key, str) or not isinstance(judge_key, str):
                _fail(f"{where}: answer_key/judge_key are missing")

            # The judge entry carries the delivered context that produced the
            # verdict. Everything about the delivery record is recomputed from
            # it, so a shortened chunk list, a fabricated stop or a zeroed hash
            # cannot replay unless the cache entry says the same thing.
            judge_response, delivery = read_cache_entry_payload_by_key(
                cache_entry_path(cache_dir, STAGE_JUDGE, judge_key),
                stage=STAGE_JUDGE,
                stage_id=report["judge"]["id"],
                request_hash=record.get("judge_request_sha256", ""),
                prompt_hash=report["judge"]["prompt_sha256"],
                mode=mode,
                key_points=gold["key_points"],
            )
            if delivery is None:
                _fail(
                    f"{where}: judge cache entry {judge_key} carries no "
                    "delivery record; replay cannot verify the delivered "
                    "context (re-record with this harness to add it)"
                )
            if delivery["delivered_chars"] > budget_value:
                _fail(
                    f"{where}: cached delivered_chars "
                    f"{delivery['delivered_chars']} exceeds the recorded "
                    f"budget {budget_value}"
                )
            for field in (
                "delivered_chars",
                "chunk_ids",
                "stop",
                "missing_chunk",
            ):
                if record.get(field) != delivery[field]:
                    _fail(
                        f"{where}: recorded {field} {record.get(field)!r} does "
                        f"not match the delivered context stored with the "
                        f"judge verdict {delivery[field]!r}"
                    )
            recomputed_context_hash = context_sha256(delivery["context"])
            if record.get("context_sha256") != recomputed_context_hash:
                _fail(
                    f"{where}: recorded context_sha256 "
                    f"{record.get('context_sha256')!r} does not match the "
                    f"delivered context stored with the judge verdict "
                    f"{recomputed_context_hash!r}"
                )

            # Rebuild both requests from that context and require the recorded
            # hashes and keys to be the ones that produced the cached entries.
            answer_request = build_answer_request(
                prompt_texts["answerer"], query, delivery["context"]
            )
            recomputed_answer_hash = request_sha256(answer_request)
            if record.get("answer_request_sha256") != recomputed_answer_hash:
                _fail(
                    f"{where}: recorded answer_request_sha256 does not match "
                    "the request rebuilt from the delivered context"
                )
            recomputed_answer_key = cache_key(
                STAGE_ANSWER,
                report["answerer"]["id"],
                answer_request,
                prompt_texts["answerer"],
                mode,
            )
            if answer_key != recomputed_answer_key:
                _fail(
                    f"{where}: recorded answer_key is not the cache key of the "
                    "answer request rebuilt from the delivered context"
                )

            judge_request = build_judge_request(
                prompt_texts["judge"],
                query,
                gold,
                record.get("answer", ""),
                delivery["context"],
            )
            recomputed_judge_hash = request_sha256(judge_request)
            if record.get("judge_request_sha256") != recomputed_judge_hash:
                _fail(
                    f"{where}: recorded judge_request_sha256 does not match the "
                    "request rebuilt from the delivered context"
                )
            recomputed_judge_key = cache_key(
                STAGE_JUDGE,
                report["judge"]["id"],
                judge_request,
                prompt_texts["judge"],
                mode,
            )
            if judge_key != recomputed_judge_key:
                _fail(
                    f"{where}: recorded judge_key is not the cache key of the "
                    "judge request rebuilt from the delivered context"
                )

            answer_response = read_cache_entry_by_key(
                cache_entry_path(cache_dir, STAGE_ANSWER, answer_key),
                stage=STAGE_ANSWER,
                stage_id=report["answerer"]["id"],
                request_hash=recomputed_answer_hash,
                prompt_hash=report["answerer"]["prompt_sha256"],
                mode=mode,
            )
            if answer_response["answer"] != record.get("answer"):
                _fail(
                    f"{where}: cached answer does not match the recorded "
                    "answer"
                )

            for field in (
                "answerable",
                "covered",
                "contradictions",
                "context_sufficient",
                "reason",
            ):
                if record.get(field) != judge_response[field]:
                    _fail(
                        f"{where}: recorded {field} "
                        f"{record.get(field)!r} does not match the cached "
                        f"verdict {judge_response[field]!r}"
                    )

            recomputed.append(
                {
                    "query": query,
                    "kind": kind,
                    "answerable": judge_response["answerable"],
                    "covered": list(judge_response["covered"]),
                    "contradictions": list(judge_response["contradictions"]),
                    "context_sufficient": judge_response[
                        "context_sufficient"
                    ],
                    "reason": judge_response["reason"],
                }
            )

        extra = sorted(set(seen) - set(golden_kinds))
        missing = sorted(set(golden_kinds) - set(seen))
        if missing or extra:
            _fail(
                f"report mode {mode!r} does not cover the golden set exactly "
                f"once; missing={missing} unexpected={extra}"
            )
        if mode_report.get("n") != len(per_query) or len(per_query) != expected_queries:
            _fail(
                f"report mode {mode!r}: n {mode_report.get('n')!r} does not "
                f"match {len(per_query)} records and {expected_queries} golden "
                "queries"
            )

        aggregate = aggregate_answerable(recomputed)
        for field in (
            "n",
            "answerable_rate",
            "context_sufficient_rate",
            "by_kind",
            "macro",
        ):
            if mode_report.get(field) != aggregate[field]:
                _fail(
                    f"report mode {mode!r}: recorded {field} "
                    f"{mode_report.get(field)!r} does not match the replay "
                    f"{aggregate[field]!r}"
                )

        included = [r for r in recomputed if r["query"] not in ambiguous]
        if not included:
            _fail(f"report mode {mode!r}: every query is flagged ambiguous")
        headline_replay = aggregate_answerable(included)
        recorded_headline = mode_report.get("headline")
        if not isinstance(recorded_headline, dict):
            _fail(f"report mode {mode!r} is missing its 'headline' block")
        for field in (
            "n",
            "answerable_rate",
            "context_sufficient_rate",
            "by_kind",
            "macro",
        ):
            if recorded_headline.get(field) != headline_replay[field]:
                _fail(
                    f"report mode {mode!r}: recorded headline {field} "
                    f"{recorded_headline.get(field)!r} does not match the "
                    f"replay {headline_replay[field]!r}"
                )
        expected_excluded = [
            _excluded_fields(r) for r in recomputed if r["query"] in ambiguous
        ]
        if mode_report.get("excluded") != expected_excluded:
            _fail(
                f"report mode {mode!r}: recorded 'excluded' records do not "
                "match the ambiguous-gold verdicts in the cache"
            )
        reports.append(
            {
                "mode": mode,
                "n": aggregate["n"],
                "answerable_rate": aggregate["answerable_rate"],
                "context_sufficient_rate": aggregate[
                    "context_sufficient_rate"
                ],
                "by_kind": aggregate["by_kind"],
                "macro": aggregate["macro"],
                "headline": {
                    "n": headline_replay["n"],
                    "answerable_rate": headline_replay["answerable_rate"],
                    "context_sufficient_rate": headline_replay[
                        "context_sufficient_rate"
                    ],
                    "by_kind": headline_replay["by_kind"],
                    "macro": headline_replay["macro"],
                },
                "excluded": expected_excluded,
            }
        )

    if not reports:
        _fail(f"report {display_path(report_file)} has no mode reports")

    if set(report_modes) != set(recorded_modes):
        missing = sorted(set(recorded_modes) - set(report_modes))
        unexpected = sorted(set(report_modes) - set(recorded_modes))
        _fail(
            f"report records the executed modes {recorded_modes} but its "
            f"report entries name {report_modes}; "
            f"missing={missing} unexpected={unexpected}"
        )

    return {"queries": len(golden_kinds), "reports": reports}
