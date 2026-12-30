#!/usr/bin/env python3
"""Offline scope selector for arm 3 (#287).

Arm 3 asks a query-side question: given only the query text, can a selector
pick the taxonomy *member* a query belongs to, before any retrieval has
happened? This tool answers it deterministically, with no model, no network,
and no access to the answer.

What it reads, and what it refuses
----------------------------------
Inputs are the golden set's ``query`` strings and, per document, only the
``cue`` and ``reason`` strings of ``benchmarks/fixture/domains.rationale.yaml``.
Nothing else.

The refusal is the point. A selector that *could* be handed the answer has not
been shown not to use it, so this one rejects an input that carries:

* an ``expect`` key (the expected file — the ground truth),
* a ``domains`` key (a scope handed in is an oracle scope),
* a member description (the taxonomy's prose names documents, so it is a
  second copy of the answer in words).

Any of the three exits 1 with a message naming the offending row and key, and
writes nothing.

Scoring
-------
``score(document) = cue_weight * |query ∩ cue| + reason_weight * |query ∩ reason|``,
tokenised lowercase with identifiers and error codes kept intact. The winning
document maps to its member via the rationale's ``domains`` list. The committed
arm weighting is ``cue x3 + reason x1`` (variant A); ``--weighting`` selects one
of the four the plan measured.

``--selector labels`` is the plan's variant C falsifier, not a weighting: it
scores each *member* by the query's token overlap with the taxonomy's
``label`` string only, and never reads the ``cue`` or ``reason`` columns or a
member ``description``. It answers "do the fixture's own labels select the
member?", which is the question the arm's anti-triviality claim rests on.

``abstain`` is true when ``score == 0`` for every document, or when the top two
documents are in *different* members and their scores tie. An abstaining row is
unscoped — the unscoped arm's behaviour on that row — not an error.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
RATIONALE_PATH = REPO_ROOT / "benchmarks" / "fixture" / "domains.rationale.yaml"
TAXONOMY_PATH = REPO_ROOT / "benchmarks" / "fixture" / "domains.yaml"

# The four weightings the plan measured (§3.5). The committed arm is "A".
WEIGHTINGS: dict[str, tuple[int, int]] = {
    "A": (3, 1),  # cue x3 + reason x1 — the arm
    "B": (3, 0),  # cue only
    "C": (0, 1),  # reason only
    "D": (1, 1),  # cue x1 + reason x1
}
COMMITTED_WEIGHTING = "A"

SELECTOR_MODES = ("lexical", "labels")

# Words a query and a cue share far too often to be evidence of anything. The
# plan says "drop stopwords of <=3 chars"; the four long ones below are added
# because each is a grammatical word that appears in the cue text as prose.
STOPWORDS = {
    "the", "and", "for", "are", "what", "when", "why", "how", "does", "did",
    "can", "could", "should", "would", "you", "your", "its", "from", "that",
    "this", "these", "those", "with", "has", "have", "had", "was", "were",
    "not", "but", "any", "all", "one", "out", "into", "than", "then", "there",
    "their", "they", "them", "about", "which", "who", "where", "will", "may",
}
# Anything <= 3 characters is dropped unless it looks like an identifier or a
# code fragment, which exact-identifier queries rely on.
SHORT_KEEP = re.compile(r"^[A-Za-z]_\w+|^[A-Z]+$")

FORBIDDEN_KEYS = ("expect", "domains")


class Refusal(Exception):
    """An input the selector must not accept."""


def tokenize(text: str) -> list[str]:
    """Lowercase word tokens, stopwords dropped, identifiers kept whole."""
    raw = re.findall(r"[A-Za-z0-9_]+", text)
    tokens: list[str] = []
    for word in raw:
        lowered = word.lower()
        if lowered in STOPWORDS:
            continue
        if len(lowered) <= 3 and not SHORT_KEEP.match(word):
            continue
        tokens.append(lowered)
    return tokens


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _describe(value) -> str:
    """A short, non-revealing description of an offending value."""
    if isinstance(value, (list, dict)):
        return f"{type(value).__name__} of length {len(value)}"
    return "a value"


def check_inputs(rows: list[dict], rationale: dict) -> None:
    """Refuse anything that could hand the selector the answer.

    Called before scoring, so a refused input produces no selection at all.
    """
    for index, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            raise Refusal(
                f"row {index}: not a mapping (got {type(row).__name__})"
            )
        for key in FORBIDDEN_KEYS:
            if key in row:
                raise Refusal(
                    f"row {index}: input carries '{key}' "
                    f"({_describe(row[key])}). The selector's input is the "
                    "query text only; a row that also carries the expected "
                    "file or a scope makes the arm an oracle in a new coat."
                )
        unexpected = sorted(set(row) & {"description", "member_description"})
        if unexpected:
            raise Refusal(
                f"row {index}: input carries a member description "
                f"({unexpected[0]}). A taxonomy description names documents; "
                "it is the answer in prose."
            )
        if not isinstance(row.get("query"), str):
            raise Refusal(f"row {index}: no 'query' string")

    documents = rationale.get("documents")
    if not isinstance(documents, dict):
        raise Refusal("rationale has no 'documents' mapping")
    for name, entry in documents.items():
        if not isinstance(entry, dict):
            raise Refusal(f"rationale document '{name}' is not a mapping")
        for key in ("cue", "reason"):
            value = entry.get(key)
            if not isinstance(value, str):
                raise Refusal(
                    f"rationale document '{name}' has no '{key}' string; the "
                    "selector reads those two columns and nothing else"
                )
        extra = sorted(set(entry) - {"cue", "reason"})
        if extra:
            # `domains` is the join the selector needs to name a *member* (not
            # a file), and `alternative`/`rejected_because` are the author's
            # rationale for the assignment. A member *description* is the thing
            # refused: it is prose naming documents, not a label.
            allowed = {
                "domains", "alternative", "rejected_because",
                "member_description", "description",
            }
            named = [key for key in extra if key not in allowed]
            descriptions = [
                key for key in extra
                if key in {"member_description", "description"}
            ]
            if descriptions:
                raise Refusal(
                    f"rationale document '{name}' carries a member description "
                    f"('{descriptions[0]}'). That is the answer in prose."
                )
            if named:
                raise Refusal(
                    f"rationale document '{name}' carries unexpected key(s) "
                    f"{named}; the selector reads 'cue' and 'reason' only"
                )


def score_documents(
    query: str, rationale: dict, weighting: str = COMMITTED_WEIGHTING
) -> list[dict]:
    """Score every document for one query; highest first, name as tie-break."""
    cue_weight, reason_weight = WEIGHTINGS[weighting]
    query_tokens = set(tokenize(query))
    scored: list[dict] = []
    for name, entry in sorted(rationale["documents"].items()):
        cue_hits = query_tokens & set(tokenize(entry["cue"]))
        reason_hits = query_tokens & set(tokenize(entry["reason"]))
        score = cue_weight * len(cue_hits) + reason_weight * len(reason_hits)
        domains = entry.get("domains") or []
        scored.append(
            {
                "document": name,
                "member": domains[0] if domains else None,
                "score": score,
                "cue_hits": sorted(cue_hits),
                "reason_hits": sorted(reason_hits),
            }
        )
    scored.sort(key=lambda row: (-row["score"], row["document"]))
    return scored


def select(
    query: str, rationale: dict, weighting: str = COMMITTED_WEIGHTING
) -> dict:
    """One selection record: the chosen member, or an abstention."""
    scored = score_documents(query, rationale, weighting)
    top = scored[0]
    runner_up = scored[1] if len(scored) > 1 else None
    margin = top["score"] - runner_up["score"] if runner_up else top["score"]

    abstain = False
    reason = None
    if top["score"] == 0:
        abstain = True
        reason = "no_tokens_matched"
    elif (
        runner_up is not None
        and runner_up["member"] != top["member"]
        and margin < 1
    ):
        abstain = True
        reason = "tie_across_members"

    return {
        "query_sha256": hashlib.sha256(query.encode("utf-8")).hexdigest(),
        "chosen_member": None if abstain else top["member"],
        "chosen_document": None if abstain else top["document"],
        "score": top["score"],
        "margin": margin,
        "abstain": abstain,
        "abstain_reason": reason,
        "weighting": weighting,
        "rationale_sha256": _digest(RATIONALE_PATH),
        "taxonomy_sha256": _digest(TAXONOMY_PATH),
        # The top two documents after the name tie-break, for the audit record.
        "candidates": [
            {"document": row["document"], "member": row["member"],
             "score": row["score"]}
            for row in scored[:2]
        ],
    }


def load_taxonomy_labels(path: Path) -> dict[str, str]:
    """Non-reserved member id -> label, read from the taxonomy (#287 variant C).

    Only the ``label`` string is read. The ``description`` beside it names
    documents and is the answer in prose, which is exactly what a labels-only
    falsifier must not see.
    """
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    entries = data.get("domains") if isinstance(data, dict) else None
    if not isinstance(entries, list) or not entries:
        raise Refusal(f"{path}: no 'domains' list")
    labels: dict[str, str] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise Refusal(f"{path}: a taxonomy entry is not a mapping")
        if entry.get("reserved"):
            continue
        member = entry.get("id")
        label = entry.get("label")
        if not isinstance(member, str) or not isinstance(label, str):
            raise Refusal(
                f"{path}: a member has no 'id'/'label' string; the labels "
                "selector reads 'label' and nothing else"
            )
        labels[member] = label
    if not labels:
        raise Refusal(f"{path}: no non-reserved member labels")
    return labels


def select_by_labels(query: str, labels: dict[str, str]) -> dict:
    """Variant C: pick a member by token overlap with its taxonomy label.

    This is the plan's labels-only falsifier, the ``list_targets(query=)``
    shape reduced to its lexical core. ``chosen_document`` is always ``None``
    — a label names a member, not a document — and the candidates are members.
    """
    query_tokens = set(tokenize(query))
    scored = [
        {
            "member": member,
            "label": label,
            "score": len(query_tokens & set(tokenize(label))),
        }
        for member, label in sorted(labels.items())
    ]
    scored.sort(key=lambda row: (-row["score"], row["member"]))
    top = scored[0]
    runner_up = scored[1] if len(scored) > 1 else None
    margin = top["score"] - runner_up["score"] if runner_up else top["score"]

    abstain = False
    reason = None
    if top["score"] == 0:
        abstain = True
        reason = "no_tokens_matched"
    elif runner_up is not None and margin < 1:
        abstain = True
        reason = "tie_across_members"

    return {
        "query_sha256": hashlib.sha256(query.encode("utf-8")).hexdigest(),
        "chosen_member": None if abstain else top["member"],
        "chosen_document": None,
        "score": top["score"],
        "margin": margin,
        "abstain": abstain,
        "abstain_reason": reason,
        "weighting": "labels",
        "rationale_sha256": None,
        "taxonomy_sha256": _digest(TAXONOMY_PATH),
        "candidates": [
            {"member": row["member"], "label": row["label"],
             "score": row["score"]}
            for row in scored[:2]
        ],
    }


def load_rationale(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise Refusal(f"{path}: rationale is not a mapping")
    return data


def load_rows(path: Path) -> list[dict]:
    """Load the golden set's rows. A JSON list or the YAML ``queries:`` list."""
    text = path.read_text(encoding="utf-8")
    data = json.loads(text) if path.suffix == ".json" else yaml.safe_load(text)
    if isinstance(data, dict):
        data = data.get("queries")
    if not isinstance(data, list):
        raise Refusal(f"{path}: no 'queries' list")
    return data


def main(argv: list[str] | None = None) -> int:
    global RATIONALE_PATH
    ap = argparse.ArgumentParser(
        description="Select a domain member per query from the query text "
                    "alone (#287 arm 3).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    ap.add_argument("--queries", required=True,
                    help="Golden query set (.yaml or .json); 'query' strings are read")
    ap.add_argument("--rationale", default=str(RATIONALE_PATH),
                    help="domains.rationale.yaml (default: the fixture's)")
    ap.add_argument("--weighting", default=COMMITTED_WEIGHTING,
                    choices=sorted(WEIGHTINGS),
                    help=f"selector variant (default: {COMMITTED_WEIGHTING})")
    ap.add_argument("--selector", default="lexical", choices=SELECTOR_MODES,
                    help="lexical reads cue/reason; labels reads the taxonomy "
                         "member labels only (the plan's variant C falsifier)")
    ap.add_argument("--json", dest="json_out", default=None,
                    help="Write the selection record here (default: stdout)")
    args = ap.parse_args(argv)

    RATIONALE_PATH = Path(args.rationale)
    try:
        rationale = load_rationale(RATIONALE_PATH)
        rows = load_rows(Path(args.queries))
        check_inputs(rows, rationale)
        labels = (
            load_taxonomy_labels(TAXONOMY_PATH)
            if args.selector == "labels"
            else None
        )
    except Refusal as exc:
        print(f"error: select_scope refuses this input: {exc}", file=sys.stderr)
        return 1
    except (OSError, yaml.YAMLError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.selector == "labels":
        records = [
            {
                "query": row["query"],
                "query_idx": index,
                **select_by_labels(row["query"], labels),
            }
            for index, row in enumerate(rows, start=1)
        ]
        payload = {
            "selector": "tools/select_scope.py --selector labels",
            "weighting": "labels",
            "cue_weight": 0,
            "reason_weight": 0,
            "label_source": "benchmarks/fixture/domains.yaml#domains[*].label",
            "rationale_sha256": None,
            "taxonomy_sha256": (
                records[0]["taxonomy_sha256"] if records else None
            ),
            "rows": len(records),
            "abstentions": sum(1 for record in records if record["abstain"]),
            "selections": records,
        }
    else:
        cue_weight, reason_weight = WEIGHTINGS[args.weighting]
        records = [
            {
                "query": row["query"],
                "query_idx": index,
                **select(row["query"], rationale, args.weighting),
            }
            for index, row in enumerate(rows, start=1)
        ]
        payload = {
            "selector": "tools/select_scope.py",
            "weighting": args.weighting,
            "cue_weight": cue_weight,
            "reason_weight": reason_weight,
            "rationale_sha256": (
                records[0]["rationale_sha256"] if records else None
            ),
            "taxonomy_sha256": (
                records[0]["taxonomy_sha256"] if records else None
            ),
            "rows": len(records),
            "abstentions": sum(1 for record in records if record["abstain"]),
            "selections": records,
        }
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    if args.json_out:
        Path(args.json_out).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
