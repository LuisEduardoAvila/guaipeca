#!/usr/bin/env python3
"""Deterministic answerer for the answerable harness tests.

Reads one JSON request from stdin and prints one JSON response. It imports only
``json`` and ``sys`` so a test can prove the request carries no gold, source or
identifier fields: if one appears, the command exits non-zero.
"""

import json
import sys

FORBIDDEN_KEYS = {
    "gold",
    "key_points",
    "kind",
    "notes",
    "expect",
    "source_path",
    "filename",
    "chunk_id",
    "evidence",
}


def main() -> int:
    try:
        request = json.load(sys.stdin)
    except Exception:
        print("canned answerer: invalid JSON on stdin", file=sys.stderr)
        return 2
    if not isinstance(request, dict):
        print("canned answerer: request is not a JSON object", file=sys.stderr)
        return 2

    forbidden = set(request) & FORBIDDEN_KEYS
    for item in request.get("context") or []:
        if isinstance(item, dict):
            forbidden |= set(item) & FORBIDDEN_KEYS
    if forbidden:
        print(
            "canned answerer: forbidden request keys: "
            + ", ".join(sorted(forbidden)),
            file=sys.stderr,
        )
        return 2

    query = request.get("query", "")
    print(json.dumps({"answer": "canned answer for: " + str(query)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
