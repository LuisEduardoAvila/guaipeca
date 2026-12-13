#!/usr/bin/env python3
"""Deterministic judge for the answerable harness tests.

Reads one JSON request from stdin and prints one JSON verdict. It imports only
``json`` and ``sys``. Every query passes except ``MISS_QUERY``: the E2E uses that
single designated miss to assert 24/25, so a canned all-pass judge cannot hide a
wiring error that drops a query. ``MISS_QUERY`` is deliberately *not* the one
gold query flagged ``ambiguous`` in answers.yaml, so the miss stays visible in
the headline aggregate as well as the full one.
"""

import json
import sys

# The one designated miss, a table-kind query that is not the ambiguous gold.
# Keep the query string identical to answers.yaml.
MISS_QUERY = "Default number of worker threads"


def main() -> int:
    try:
        request = json.load(sys.stdin)
    except Exception:
        print("canned judge: invalid JSON on stdin", file=sys.stderr)
        return 2
    if not isinstance(request, dict):
        print("canned judge: request is not a JSON object", file=sys.stderr)
        return 2

    gold = request.get("gold")
    if not isinstance(gold, dict):
        print("canned judge: missing gold object", file=sys.stderr)
        return 2
    key_points = gold.get("key_points")
    if not isinstance(key_points, list):
        print("canned judge: missing gold.key_points", file=sys.stderr)
        return 2

    if request.get("query") == MISS_QUERY:
        verdict = {
            "answerable": False,
            "covered": [],
            "contradictions": [],
            "context_sufficient": True,
            "reason": "canned miss: the answer states no key point",
        }
    else:
        verdict = {
            "answerable": True,
            "covered": list(range(len(key_points))),
            "contradictions": [],
            "context_sufficient": True,
            "reason": "canned: all key points covered",
        }
    print(json.dumps(verdict))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
